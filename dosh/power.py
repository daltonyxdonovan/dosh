"""The power modal: reboot, power off, and the bootloader -- three squares.

A phone has no way to ask for these.  ``dosh`` owns the lock screen, the bar and the
homescreen, and none of them could shut the phone down, so the only ways out of a
running session were a terminal (``systemctl reboot``) or the PMIC's own ~10 s hard
power-off on the button.  This is the missing menu, and it is opened by **holding** the
power button: ``pu-screen`` (the port's ``tools/screen-idle.py``) reads the KEY_POWER press and its
release, and when the button is still down after ~1.5 s it runs ``dosh power`` in the
session.  Nothing in here reads the button.

Three squares, and what each one actually runs:

* **Reboot** -- ``systemctl reboot``.
* **Power off** -- ``systemctl poweroff``.
* **Bootloader** -- the *port's* way into fastboot; read the next paragraph before
  changing it.

Both of the systemd ones are permitted to the session user with no password prompt when
the session is the active one: polkit's ``org.freedesktop.login1.reboot`` and
``...power-off`` both carry ``implicit active: yes``, measured on this phone with
``pkcheck --action-id org.freedesktop.login1.reboot --process <a pid in session 1>``
-> exit 0.  So these two are a plain ``systemctl``, not a sudo dance: there is no
password prompt to answer on a phone.

The bootloader is different, and this is where honesty matters more than features.
This device's bootloader is Google's ABL, and the way into it is documented in
the port's ``docs/FASTBOOT.md``: write ``bootonce-bootloader`` into the Bootloader Control
Block in the ``misc`` partition, at offset 0 (AOSP's ``struct bootloader_message.command``),
and reset -- ABL consumes it and boots fastboot instead of the slot.  The port has done
exactly that many times (its ``scripts/55-fastboot.sh``, the rescue initramfs, ``bin/pu
fastboot``).  That write needs **root**: ``/dev/disk/by-partlabel/misc`` is
``brw-rw---- root:disk`` and the session user is not in ``disk``, measured on the phone.
So the square runs ``pu-bootloader`` -- the port's device-side helper for that documented
write -- if it is installed, and *says so plainly* when it is not permitted rather than
doing nothing (see :func:`failure_message`).  Do not replace this with a write to some
other offset or a guessed partition: a wrong write there is bricking-class, and the
repository is the only thing that says which write is right.

Shape, and why each part is the way it is:

* A ``Gtk.Application`` (``io.dosh.Power``), like every other dosh surface, so a second
  ``dosh power`` raises the running modal instead of stacking a second one, and so
  ``do_activate`` can toggle it (the hold that opened it closes it again).
* The layer is ``overlay``, anchored to every edge with ``exclusive_zone=-1``: it is a
  modal and has to cover the bar and the homescreen, and the scrim is what makes the
  desktop behind it read as *inactive* rather than as something to tap.
* Every backend call goes on a worker thread and lands on the main loop, exactly as the
  settings panel does it: ``systemctl reboot`` can take a moment on a loaded phone, and
  a modal that freezes mid-tap is indistinguishable from one that crashed.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
from typing import List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from dosh import theme, util, widgets  # noqa: E402

APPLICATION_ID = "io.dosh.Power"
LAYER_NAMESPACE = "dosh-power"

#: The three actions, in the order the owner named them.  Plain strings, so the CLI,
#: the tests and the widgets all name the same thing.
REBOOT = "reboot"
POWEROFF = "poweroff"
BOOTLOADER = "bootloader"

ACTIONS: Tuple[str, ...] = (REBOOT, POWEROFF, BOOTLOADER)

#: What each square says, and it has to be what it does.
LABELS = {
    REBOOT: "Reboot",
    POWEROFF: "Power off",
    BOOTLOADER: "Bootloader",
}

#: The two squares systemd owns.  Tuples, not shell strings: there is no shell here, so
#: nothing in this module can be argued with by an environment variable full of
#: metacharacters.
SYSTEMD_COMMANDS = {
    REBOOT: ("systemctl", "reboot"),
    POWEROFF: ("systemctl", "poweroff"),
}

#: The port's device-side helper for the BCB write in docs/FASTBOOT.md.  Installed by
#: the port's scripts/60-rootfs.sh; if it is not on this image the square says so.
BOOTLOADER_COMMAND = "pu-bootloader"

#: ...overridable for a port whose helper is named something else.  A single command and
#: its arguments, split with shlex (so a path with spaces is quotable) but never handed
#: to a shell.
BOOTLOADER_ENV = "DOSH_BOOTLOADER_COMMAND"

#: How long a square's command may take before it is called a failure.  systemctl's
#: reboot/poweroff return as soon as the job is queued, so this is generous.
COMMAND_TIMEOUT = 15.0

#: The honest line when the bootloader cannot be reached, and it is long on purpose: a
#: silent failure here looks exactly like a working button.
BOOTLOADER_NEEDS_ROOT = (
    "The bootloader write needs root: it writes the BCB command in the misc "
    "partition (docs/FASTBOOT.md), and this session cannot. Nothing was changed."
)
BOOTLOADER_MISSING = (
    "No {0} on this image. The port's way into fastboot is the BCB write "
    "(docs/FASTBOOT.md); install the helper or set ${1}."
)

#: Icons per square, with the fallbacks dosh has needed elsewhere on this image.
ICONS = {
    REBOOT: ("system-reboot-symbolic", "view-refresh-symbolic"),
    POWEROFF: ("system-shutdown-symbolic", "system-log-out-symbolic"),
    BOOTLOADER: ("system-software-install-symbolic", "drive-harddisk-symbolic"),
}


def bootloader_argv() -> List[str]:
    """The bootloader square's command: ``$DOSH_BOOTLOADER_COMMAND`` or the helper."""
    override = os.environ.get(BOOTLOADER_ENV, "").strip()
    if override:
        return shlex.split(override)
    return [BOOTLOADER_COMMAND]


def command_for(action: str) -> List[str]:
    """The argv one square runs.  Raises ``KeyError`` for a name that is not a square."""
    if action in SYSTEMD_COMMANDS:
        return list(SYSTEMD_COMMANDS[action])
    if action == BOOTLOADER:
        return bootloader_argv()
    raise KeyError("no such power action: {0!r}".format(action))


def command_line(action: str) -> str:
    """The same argv as one line, for the log and for the tooltip."""
    return " ".join(shlex.quote(part) for part in command_for(action))


def failure_message(action: str, code: int, detail: str) -> str:
    """What to say when a square's command did not succeed.

    Its own function, and tested, because a failure that says nothing useful is the
    failure this module exists to avoid: the bootloader square is the one that will meet
    a *permission* wall on this image, and "permission denied" with no reason attached is
    a bug report waiting to happen.  ASCII only, and short: it is drawn on a phone.
    """
    lines = (detail or "").strip().splitlines()
    reason = lines[0].strip() if lines else "no output"
    line = "{0} failed ({1}): {2}".format(command_line(action), code, reason)
    if action != BOOTLOADER:
        return line
    if code == 127:
        return line + "  " + BOOTLOADER_MISSING.format(BOOTLOADER_COMMAND, BOOTLOADER_ENV)
    return line + "  " + BOOTLOADER_NEEDS_ROOT


class PowerModal(Gtk.Application):
    """The power modal, as a GApplication so ``dosh power`` toggles it."""

    def __init__(self) -> None:
        super().__init__(application_id=APPLICATION_ID)
        self.window: Optional[Gtk.Window] = None
        self.note: Optional[Gtk.Label] = None
        self.buttons: List[Gtk.Button] = []
        self._busy = False

    # -- application lifecycle -------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        theme.install_css()

    def do_activate(self) -> None:
        """Raise the modal -- or drop it again, if it is already up.

        The toggle is what makes the hold idempotent: the hold that opened the modal
        closes it on the next hold, and ``dosh power`` from a terminal does the same.
        """
        window = self._build()
        if window.get_visible():
            self.hide()
            return
        self._busy = False
        self._set_sensitive(True)
        self._set_note("")
        window.set_visible(True)
        window.present()

    # -- building --------------------------------------------------------

    def _build(self) -> Gtk.Window:
        if self.window is not None:
            return self.window
        window = theme.make_window(
            self,
            css_class="power-window",
            title="dosh power",
            size=(theme.PHONE_WIDTH, theme.PHONE_HEIGHT),
        )
        layered = theme.configure_layer(
            window,
            namespace=LAYER_NAMESPACE,
            layer="overlay",
            anchors=("top", "bottom", "left", "right"),
            exclusive_zone=-1,
            keyboard_mode="none",
        )
        if layered:
            # Sized by the compositor (the homescreen's note: a window that refuses to
            # be resized keeps its default and ends up a column in a wider panel).
            window.set_resizable(True)

        # The scrim fills the surface and dims everything under it; the card sits in the
        # middle of it.  Two boxes, because a card that is also the scrim is how the
        # first lock screen painted one band across the middle of the panel.
        scrim = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scrim.add_css_class("power-scrim")
        scrim.set_hexpand(True)
        scrim.set_vexpand(True)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("power-card")
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)
        card.append(self._header())
        card.append(self._squares())
        self.note = widgets.label("", "power-note", xalign=0.0)
        self.note.set_visible(False)
        self.note.set_wrap(True)
        card.append(self.note)

        scrim.append(card)
        window.set_child(scrim)
        self.window = window
        return window

    def _header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("power-header")
        header.append(widgets.label("Power", "power-title"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        header.append(
            widgets.icon_button(
                "close",
                tooltip="cancel",
                on_click=lambda _button: self.hide(),
            )
        )
        return header

    def _squares(self) -> Gtk.Box:
        """The three squares, side by side, each one a thumb-sized button."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("power-squares")
        row.set_homogeneous(True)
        for action in ACTIONS:
            row.append(self._square(action))
        return row

    def _square(self, action: str) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("power-square")
        button.add_css_class(action)
        button.set_has_frame(False)
        button.set_tooltip_text(command_line(action))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(theme.image(*ICONS[action], size=30, css_class="power-square-icon"))
        label = widgets.label(LABELS[action], "power-square-label", xalign=0.5)
        label.set_justify(Gtk.Justification.CENTER)
        label.set_wrap(True)
        box.append(label)

        button.set_child(box)
        button.connect("clicked", lambda _button: self._on_action(action))
        self.buttons.append(button)
        return button

    # -- actions ---------------------------------------------------------

    def _on_action(self, action: str) -> None:
        """Run one square, off the main loop (the settings panel's rule: never freeze).

        The buttons go insensitive while it runs so a double tap cannot queue the same
        command twice -- a real risk with a reboot: the first ``systemctl reboot`` takes
        a second or two to bring the session down, and the modal is still on screen.
        """
        if self._busy:
            return
        self._busy = True
        self._set_sensitive(False)
        self._set_note("running: {0}".format(command_line(action)))
        util.log("power: running {0}".format(command_line(action)))
        threading.Thread(target=self._run, args=(action,), daemon=True).start()

    def _run(self, action: str) -> None:
        """The worker half: run it, then hand the result back to the main loop."""
        argv = command_for(action)
        try:
            result = subprocess.run(
                argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT
            )
            code, out, err = result.returncode, result.stdout or "", result.stderr or ""
        except FileNotFoundError as error:
            code, out, err = 127, "", str(error)
        except subprocess.TimeoutExpired:
            code, out, err = 124, "", "timed out after {0:g}s".format(COMMAND_TIMEOUT)
        except OSError as error:  # pragma: no cover - unusual process limits
            code, out, err = 126, "", str(error)
        GLib.idle_add(self._finish, action, code, out, err)

    def _finish(self, action: str, code: int, out: str, err: str) -> bool:
        """Back on the main loop with the result.  Returns ``False`` to drop the source.

        A success on reboot/poweroff hides the modal: the phone is going down and there
        is nothing else to draw.  A *failure* stays on screen with the reason, because a
        square that did nothing and a square that worked look identical otherwise -- and
        the bootloader square is the one that will fail here.
        """
        self._busy = False
        if code == 0:
            util.log(
                "power: {0} accepted ({1})".format(command_line(action), LABELS[action])
            )
            self.hide()
            return GLib.SOURCE_REMOVE
        util.log("power: {0} -> exit {1}".format(command_line(action), code))
        self._set_sensitive(True)
        self._set_note(failure_message(action, code, err or out))
        return GLib.SOURCE_REMOVE

    # -- state -----------------------------------------------------------

    def _set_sensitive(self, sensitive: bool) -> None:
        for button in self.buttons:
            button.set_sensitive(sensitive)

    def _set_note(self, text: str) -> None:
        if self.note is None:
            return
        self.note.set_text(text)
        self.note.set_visible(bool(text))

    def hide(self) -> None:
        """Hide, not destroy: reopening is instant and the card keeps its shape."""
        if self.window is not None:
            self.window.set_visible(False)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for ``dosh power``.

    Only the program name is forwarded: anything after it is dosh's own CLI syntax, and
    GApplication would try to parse it as options.
    """
    import sys

    if theme.display_missing():
        util.log("dosh power needs a display: WAYLAND_DISPLAY and DISPLAY are unset")
        return 1
    return theme.run_application(PowerModal(), [sys.argv[0]])
