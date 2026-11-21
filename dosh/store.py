"""The notification store: the one source of truth for the centre.

Design rules, and the reasons for them:

* **The JSON file is authoritative.**  The daemon, the CLI and the centre are
  separate processes, so anything held only in memory can be lost.  Every
  mutating call re-reads the file, applies one change, and writes it back
  atomically, under an advisory ``flock``.  That makes ``dosh notify pin 3`` safe
  while the daemon is running, and means the daemon never has to be the only
  writer.
* **Nothing here imports gi.**  The store is exercised by the test suite with no
  session bus, no display and no compositor.
* **Untrusted markup never survives.**  Clients may send Pango markup; dosh
  strips it, so nothing a notification says can reflow or restyle the shell.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import html
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from dosh import paths, util

#: Bumped when the on-disk shape changes incompatibly.
SCHEMA_VERSION = 1

#: Expiry used when a client asks for the protocol default (``-1``).
DEFAULT_TIMEOUT_MS = 8000

#: Hard cap on retained notifications; the oldest unpinned ones are dropped.
MAX_NOTES = 64

#: Urgency levels from the notification spec.
URGENCY_LOW, URGENCY_NORMAL, URGENCY_CRITICAL = 0, 1, 2

SUMMARY_LIMIT = 200
BODY_LIMIT = 2000
APP_LIMIT = 80
ACTION_LIMIT = 64

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TAG = re.compile(r"</?[a-zA-Z][^>]{0,200}>")
_ENTITY = re.compile(r"&(#x?[0-9a-fA-F]{1,6}|[a-zA-Z]{2,10});")


class StoreError(RuntimeError):
    """Raised for store problems the caller should report to the user."""


def strip_markup(text: str) -> str:
    """Turn possibly-marked-up notification text into plain text."""
    text = _ENTITY.sub(lambda match: _unescape(match.group(0)), text)
    return _TAG.sub("", text)


def _unescape(entity: str) -> str:
    try:
        return html.unescape(entity)
    except Exception:  # pragma: no cover - html.unescape is very forgiving
        return entity


def clean_text(value: Any, limit: int) -> str:
    """Coerce anything a client sent into a bounded, plain, single-block string."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = strip_markup(value)
    value = _CONTROL.sub("", value)
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value).strip()
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "\u2026"
    return value


def _as_int(value: Any, default: int = 0, low: Optional[int] = None,
            high: Optional[int] = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if low is not None:
        number = max(low, number)
    if high is not None:
        number = min(high, number)
    return number


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def relative_time(timestamp: float, now: Optional[float] = None) -> str:
    """A compact age: ``now``, ``4m``, ``3h``, ``2d``, or ``6 Nov``."""
    if not timestamp:
        return ""
    now = time.time() if now is None else now
    delta = max(0.0, now - float(timestamp))
    if delta < 45:
        return "now"
    if delta < 90:
        return "1m"
    minutes = delta / 60.0
    if minutes < 60:
        return "{0:.0f}m".format(minutes)
    hours = minutes / 60.0
    if hours < 24:
        return "{0:.0f}h".format(hours)
    days = hours / 24.0
    if days < 7:
        return "{0:.0f}d".format(days)
    return time.strftime("%-d %b", time.localtime(timestamp))


@dataclass
class Note:
    """One notification, as dosh remembers it."""

    id: int = 0
    app: str = ""
    icon: str = ""
    summary: str = ""
    body: str = ""
    actions: Tuple[Tuple[str, str], ...] = ()
    urgency: int = URGENCY_NORMAL
    created: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    pinned: bool = False
    transient: bool = False
    progress: int = -1

    def __post_init__(self) -> None:
        self.id = _as_int(self.id, 0)
        self.app = clean_text(self.app, APP_LIMIT)
        self.icon = clean_text(self.icon, APP_LIMIT)
        self.summary = clean_text(self.summary, SUMMARY_LIMIT)
        self.body = clean_text(self.body, BODY_LIMIT)
        self.actions = _clean_actions(self.actions)
        self.urgency = _as_int(self.urgency, URGENCY_NORMAL, 0, 2)
        try:
            self.created = float(self.created)
        except (TypeError, ValueError):
            self.created = time.time()
        if self.expires_at is not None:
            try:
                self.expires_at = float(self.expires_at)
            except (TypeError, ValueError):
                self.expires_at = None
        self.pinned = _as_bool(self.pinned)
        self.transient = _as_bool(self.transient)
        self.progress = _as_int(self.progress, -1, -1, 100)

    # -- semantics -------------------------------------------------------

    @property
    def title(self) -> str:
        """The headline: summary, else body, else the app."""
        return self.summary or self.body or self.app or "Notification"

    def default_action(self) -> Optional[str]:
        """The action key to invoke when the body is tapped, if any."""
        for key, _label in self.actions:
            if key == "default":
                return key
        return self.actions[0][0] if self.actions else None

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.pinned or self.expires_at is None:
            return False
        now = time.time() if now is None else now
        return self.expires_at <= now

    def has_actions(self) -> bool:
        return bool(self.actions)

    # -- serialisation ---------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "app": self.app,
            "icon": self.icon,
            "summary": self.summary,
            "body": self.body,
            "actions": [list(pair) for pair in self.actions],
            "urgency": self.urgency,
            "created": round(self.created, 3),
            "expires_at": None if self.expires_at is None else round(self.expires_at, 3),
            "pinned": self.pinned,
            "transient": self.transient,
            "progress": self.progress,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "Note":
        if not isinstance(raw, dict):
            raise ValueError("notification row is not an object")
        return cls(
            id=raw.get("id", 0),
            app=raw.get("app", ""),
            icon=raw.get("icon", ""),
            summary=raw.get("summary", ""),
            body=raw.get("body", ""),
            actions=raw.get("actions", ()),
            urgency=raw.get("urgency", URGENCY_NORMAL),
            created=raw.get("created", time.time()),
            expires_at=raw.get("expires_at"),
            pinned=raw.get("pinned", False),
            transient=raw.get("transient", False),
            progress=raw.get("progress", -1),
        )


def _clean_actions(raw: Any) -> Tuple[Tuple[str, str], ...]:
    """Normalise the spec's flat ``[key, label, key, label]`` list into pairs."""
    if raw is None:
        return ()
    if isinstance(raw, dict):
        raw = [item for pair in raw.items() for item in pair]
    if not isinstance(raw, (list, tuple)):
        return ()
    items: List[Any] = list(raw)
    if items and all(
        isinstance(item, (list, tuple)) and len(item) == 2 for item in items
    ):
        items = [entry for pair in items for entry in pair]
    pairs: List[Tuple[str, str]] = []
    for index in range(0, len(items) - 1, 2):
        key = clean_text(items[index], ACTION_LIMIT)
        label = clean_text(items[index + 1], ACTION_LIMIT)
        if key:
            pairs.append((key, label or key))
    return tuple(pairs)


class Store:
    """Reads and writes ``notifications.json``."""

    def __init__(self, path: Optional[os.PathLike] = None) -> None:
        self.path = Path(path) if path is not None else paths.store_file()
        self._notes: List[Note] = []
        self._next_id = 1
        self._digest = ""
        self._loaded = False
        self.load()

    # -- reading ---------------------------------------------------------

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def load(self) -> None:
        """Force a read from disk (quarantining a corrupt file)."""
        self._ensure_dir()
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self._notes, self._next_id, self._digest = [], 1, ""
            self._loaded = True
            return
        except OSError as error:
            raise StoreError("cannot read {0}: {1}".format(self.path, error)) from error
        self._apply(raw)

    def reload_if_changed(self) -> bool:
        """Re-read only if the bytes on disk moved.  True when state changed."""
        self._ensure_dir()
        try:
            raw = self.path.read_bytes()
        except (FileNotFoundError, OSError):
            if self._loaded and not self._notes and not self._digest:
                return False
            self._notes, self._next_id, self._digest = [], 1, ""
            self._loaded = True
            return True
        digest = hashlib.sha1(raw).hexdigest()
        if self._loaded and digest == self._digest:
            return False
        self._apply(raw, digest=digest)
        return True

    def digest(self) -> str:
        """Fingerprint of current state, for change detection in the UI."""
        return self._digest

    def _apply(self, raw: bytes, digest: Optional[str] = None) -> None:
        self._digest = digest if digest is not None else hashlib.sha1(raw).hexdigest()
        self._loaded = True
        if not raw.strip():
            self._notes, self._next_id = [], 1
            return
        try:
            document = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            self._quarantine("not valid JSON: {0}".format(error))
            return
        if not isinstance(document, dict):
            self._quarantine("top level value is not an object")
            return
        notes: List[Note] = []
        skipped = 0
        for row in document.get("notes") or []:
            try:
                note = Note.from_dict(row)
            except (ValueError, TypeError):
                skipped += 1
                continue
            if not (note.summary or note.body or note.app):
                # A row that says nothing is junk, not a notification: the centre
                # would render it as a blank card.
                skipped += 1
                continue
            notes.append(note)
        self._notes = notes
        highest = max((note.id for note in notes), default=0)
        self._next_id = max(_as_int(document.get("next_id"), 1), highest + 1, 1)
        if skipped:
            util.log("ignored {0} unreadable notification row(s)".format(skipped))

    def _quarantine(self, reason: str) -> None:
        target = self.path.with_name(
            "{0}.corrupt-{1}".format(self.path.name, int(time.time()))
        )
        try:
            os.replace(self.path, target)
            util.log("notification store was {0}; moved to {1}".format(reason, target))
        except OSError as error:  # pragma: no cover - unusual filesystem trouble
            util.log("notification store was {0} and could not be moved: {1}".format(reason, error))
        self._notes, self._next_id, self._digest = [], 1, ""

    def all(self) -> List[Note]:
        """Every live note: pinned first, newest first inside each group.

        Notes past their expiry are hidden here rather than deleted: reads must
        not write, and dosh has to behave when no daemon is running to reap them.
        """
        self.reload_if_changed()
        moment = time.time()
        live = [note for note in self._notes if not note.is_expired(moment)]
        return sorted(live, key=lambda note: (not note.pinned, -note.created, -note.id))

    def is_empty(self) -> bool:
        return not self.all()

    def badge(self) -> int:
        """What the pill shows: everything still in the centre."""
        return len(self.all())

    def count(self) -> int:
        """``io.dosh.Shell`` speaks "count"; :meth:`badge` is the same number."""
        return self.badge()

    def get(self, note_id: int) -> Optional[Note]:
        self.reload_if_changed()
        for note in self._notes:
            if note.id == note_id:
                return note
        return None

    def next_expiry(self, now: Optional[float] = None) -> Optional[float]:
        """When the daemon should next wake to expire something (or ``None``)."""
        self.reload_if_changed()
        candidates = [
            note.expires_at
            for note in self._notes
            if note.expires_at is not None and not note.pinned
        ]
        return min(candidates) if candidates else None

    # -- writing ---------------------------------------------------------

    def add(self, note: Note, *, replaces_id: int = 0) -> Note:
        """Insert a notification, replacing an earlier one when asked."""
        with self._locked():
            if replaces_id:
                existing = self._find(replaces_id)
                if existing is not None:
                    note.id = existing.id
                    note.pinned = existing.pinned
                    with contextlib.suppress(ValueError):
                        self._notes[self._notes.index(existing)] = note
                    self._save()
                    return note
            note.id = self._next_id
            self._next_id += 1
            self._notes.append(note)
            self._prune()
            self._save()
            return note

    def dismiss(self, note_id: int) -> bool:
        """Drop one notification.  True when it existed."""
        with self._locked():
            note = self._find(note_id)
            if note is None:
                return False
            self._notes.remove(note)
            self._save()
            return True

    def set_pinned(self, note_id: int, pinned: bool) -> bool:
        """Pin (keep, exempt from expiry and from clear-all) or unpin one note.

        Unpinning gives the note a fresh window instead of letting a stale expiry
        delete it the instant you look at it again.
        """
        with self._locked():
            note = self._find(note_id)
            if note is None:
                return False
            note.pinned = bool(pinned)
            if not note.pinned and note.expires_at is not None:
                note.expires_at = max(note.expires_at, time.time() + DEFAULT_TIMEOUT_MS / 1000.0)
            self._save()
            return True

    def toggle_pinned(self, note_id: int) -> Optional[bool]:
        """Flip the pin.  New state, or ``None`` when the id is unknown."""
        with self._locked():
            note = self._find(note_id)
            if note is None:
                return None
            note.pinned = not note.pinned
            if not note.pinned and note.expires_at is not None:
                note.expires_at = max(note.expires_at, time.time() + DEFAULT_TIMEOUT_MS / 1000.0)
            self._save()
            return note.pinned

    def clear(self, *, include_pinned: bool = False) -> List[Note]:
        """Remove everything (or everything unpinned).  Returns what went."""
        with self._locked():
            if include_pinned:
                removed, keep = list(self._notes), []
            else:
                removed = [note for note in self._notes if not note.pinned]
                keep = [note for note in self._notes if note.pinned]
            if not removed:
                return []
            self._notes = keep
            self._save()
            return removed

    def expire(self, now: Optional[float] = None) -> List[Note]:
        """Drop unpinned notes whose time is up.  Returns what went."""
        moment = time.time() if now is None else now
        with self._locked():
            going = [note for note in self._notes if note.is_expired(moment)]
            if not going:
                return []
            self._notes = [note for note in self._notes if not note.is_expired(moment)]
            self._save()
            return going

    # -- internals -------------------------------------------------------

    def _find(self, note_id: int) -> Optional[Note]:
        for note in self._notes:
            if note.id == note_id:
                return note
        return None

    def _prune(self) -> None:
        if len(self._notes) <= MAX_NOTES:
            return
        overflow = len(self._notes) - MAX_NOTES
        victims = sorted(
            (note for note in self._notes if not note.pinned),
            key=lambda note: (note.created, note.id),
        )[:overflow]
        for victim in victims:
            self._notes.remove(victim)

    def _ensure_dir(self) -> None:
        directory = self.path.parent
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(directory, 0o700)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Exclusive cross-process lock, plus a fresh read of the file.

        Mutations always start from what is on disk, so the daemon and a CLI
        invocation cannot clobber each other's work.
        """
        self._ensure_dir()
        handle = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.load()
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(handle, fcntl.LOCK_UN)
            os.close(handle)

    def _document(self) -> Dict[str, Any]:
        highest = max((note.id for note in self._notes), default=0)
        return {
            "version": SCHEMA_VERSION,
            "next_id": max(self._next_id, highest + 1),
            "notes": [note.to_dict() for note in self._notes],
        }

    def _save(self) -> None:
        self._ensure_dir()
        payload = json.dumps(self._document(), ensure_ascii=False, indent=1).encode("utf-8")
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
        self._digest = hashlib.sha1(payload).hexdigest()
        self._loaded = True


def sorted_like_ui(notes: Iterable[Note]) -> List[Note]:
    """Same order the UI uses, for callers that already hold a list."""
    return sorted(notes, key=lambda note: (not note.pinned, -note.created, -note.id))


def actions_to_pairs(raw: Sequence[Any]) -> Tuple[Tuple[str, str], ...]:
    """The daemon's view of an incoming ``actions`` array."""
    return _clean_actions(list(raw))

