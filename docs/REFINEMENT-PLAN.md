# dosh audit, and a plan to refine it

An audit of the tree at `17b768d`, with every finding tied to a file and a line you
can open.  It is written the way the rest of dosh is written: state the fact, then
say what to do about it.  Priorities are the ones the commit history already uses
(`P0` = wrong or dead, `P1` = truth and correctness, `P2` = missing wiring, `P3` =
polish).

This file is a plan, and the work is underway: the P0 and P1 items and most of P2
are done.  See **Status** at the end for what landed and what is still open.

---

## What is actually here

The README describes a shell that owns "exactly seven things" and says, out loud,
"no settings app."  The code has moved well past that: there is a full settings
panel, a power modal, an app drawer, a lock curtain, a bottom handle and a live
traffic readout.  That is not a criticism of the additions -- each one is
motivated in its own module docstring -- it is a statement that the *prose* has
fallen behind the *code*, and the prose is what a new contributor (or the owner,
six months from now) reads first.

Measured state:

| | |
| --- | --- |
| Python | 14 modules draw GTK; 9 are stdlib-only (`store`, `traffic`, `apps`, `focus`, `network`, `bluetooth`, `device`, `palette`, `util`) |
| Tests | 455 `def test_` methods across 21 files |
| Pass on a box with no `gi` | 222, in 0.6 s (`test_store`, `test_traffic`, `test_apps`, `test_focus`, `test_network`, `test_bluetooth`, `test_device`, `test_palette`) |
| Fail on a box with no `gi` | 21, **all** of them `ModuleNotFoundError: No module named 'gi'` -- an environment gap, not a code defect |
| Surfaces drawn | bar (waybar), notification centre, homescreen, app drawer, settings, lock curtain, bottom handle, power modal |

The good news first, because it is real: the store, the tree of pure functions,
the palette drift test, and the docstrings are of a high standard.  `dosh/store.py`
is the model the rest of the tree is clearly written against, and the pure-function
seams (`travel`, `should_unlock`, `should_go_home`, `summary`, `split_terse`,
`columns_for`, `payload`) are exactly the right shape for a phone you cannot attach
a debugger to.  Most of what follows is drift and unfinished edges, not rot.

### The working tree is mid-feature

`git status` at `17b768d` is not clean:

* `dosh/network.py` (+69) and `tests/test_network.py` (+107) are modified and
  uncommitted -- an in-progress fix for "a saved Wi-Fi profile cannot have its
  secret replaced" (`network._rejoin`), with its tests.  Finish and commit this
  before anything else; an uncommitted correctness fix is the easiest thing to lose.
* `dosh/screen.py` is **untracked** -- a new, complete, never-wired module (see
  P0.1).  It has never been committed, which is consistent with it having no caller:
  the feature was started and paused.

---


## P0 -- wrong, dead, or dishonest

### 1. `dosh/screen.py` is orphaned, 185 lines of it

`screen.py` owns the screen-timeout file (`~/.config/dosh/screen.json`) that the
port's `pu-screen` daemon reads.  It is written with the same care as everything
else, it is **untracked in git**, and it is **imported by nothing**:

```
$ grep -rn 'import screen\|dosh.screen' dosh/
dosh/screen.py:131:    """Where the setting lives: ..."""   # only its own docstring
```

The Settings panel's "Display" page (`dosh/settings.py:679` `_display_page`) offers
brightness and nothing else, so the timeout has no UI, no CLI verb and no caller.
Two of its docstrings promise a test that does not exist:

* `screen.py:66` -- "``tests/test_screen.py`` fails if this one drifts"
* `screen.py:56` -- the `SCREEN_SETTING_RELPATH` contract

`tests/test_screen.py` is not in `tests/`.

**Do:** either wire it in (it belongs on the Display page beside brightness, as a
row of `screen.choices()` values -- the function `choices()` exists for exactly
that and is already pure) **and** add `tests/test_screen.py` for `read`, `write`,
`normalise`, `label`, and the "a missing/broken file is not `0`" rule; or delete
`screen.py` until the port daemon that reads it is in this repo.  Do not leave a
module that documents a test it does not have.

### 2. Dead code in `dosh/appdrawer.py`

```python
# dosh/appdrawer.py:284-297
def main(argv: Optional[List[str]] = None) -> int:
    ...
    return theme.run_application(AppDrawer(), [sys.argv[0]])

    return button          # <- unreachable, and `button` is undefined
```

The trailing `return button` is a paste artefact.  It cannot execute (there is a
`return` above it) so it is invisible at runtime, which is precisely why it has
survived.  **Do:** delete the last two lines.

### 3. The daemon advertises `body-markup` and then strips markup

`dosh/notifyd.py:44`:

```python
CAPABILITIES = ["actions", "body", "body-markup", "icon-static", "persistence"]
```

but `dosh/store.py:59` `strip_markup()` removes every `<tag>` from a note before it
is ever stored, deliberately and with a good reason (untrusted markup must not
reflow the shell).  A client that reads `body-markup` in `GetCapabilities` will
send `<b>bold</b>` and dosh will render `bold`.  Advertising a capability the
implementation intentionally does not honour is the one thing the rest of this
codebase is careful never to do.

**Do:** drop `"body-markup"` from `CAPABILITIES` (least code, most honest), *or*,
if markup is wanted, render it through `Gtk.Label`'s Pango escaping with an
allow-list of `b/i/u/span` -- a larger change.  Dropping the string is the right P1.

---

## P1 -- truth in the prose

### 4. The README describes a shell that no longer exists

| Claim | File:line | Truth |
| --- | --- | --- |
| "it owns exactly seven things" | `README.md:6` | twelve surfaces now |
| "No window switcher, **no settings app**, no dock, no widgets" | `README.md:31` | `dosh/settings.py` is 1036 lines with Network, Bluetooth, Sound, Display, About |
| "waybar, **56px**" | `README.md:8` | `homescreen.BAR_HEIGHT = 62` and `data/waybar/config.jsonc` `"height": 62`; `tests/test_bar.py:119` asserts they match -- the README is the only place still saying 56 |
| "225 tests, about thirteen seconds" | `README.md:220` | 455 test methods; the pure subset is 222 in 0.6 s |
| Environment table | `README.md:177` | missing `DOSH_APPS_DIRS`, `DOSH_BACKLIGHT_DIR`, `DOSH_BOOTLOADER_COMMAND`, `DOSH_DEBUG`, `DOSH_NET_DIR`, `DOSH_OSK_HOOK`, `DOSH_OSK_WITH_TERMINAL` -- all of which the code reads |
| Command line | `README.md:150` | no `dosh settings`, no `dosh power`, no `dosh apps close` |
| "Volume and brightness ... neither is on the homescreen" | `README.md:244` | both are now in Settings (`dosh/device.py`), which the section does not mention |
| ASCII art | `README.md:36` | no Settings button, no Traffic tile, no drawer |

**Do:** rewrite the intro to name the surfaces as they are, add Settings/Power/
App-drawer/Traffic to the "What is on the phone" table and the CLI block, correct
56 -> 62, correct the test count, and complete the environment table.  The README
is the front door; it should not be the least accurate file in the repo.

### 5. `docs/ARCHITECTURE.md` says "Five surfaces"

`docs/ARCHITECTURE.md:3` opens "Five surfaces, one file" and enumerates the bar,
centre, daemon, homescreen, app drawer, lock and handle.  It never mentions
Settings, the power modal or the traffic readout, and it does not carry the
`screen.json` contract that `dosh/screen.py` describes as load-bearing.  **Do:**
add a short section per new surface in the same voice the existing sections use
(what it is, the one decision worth stating), and fold in the `screen.json`
cross-process contract from `screen.py`'s docstring.

### 6. `dosh/__init__.py` says "four things"

`dosh/__init__.py:3` -- "dosh is deliberately small.  It owns four things and
nothing else" -- then lists bar, daemon, centre, homescreen.  Settings, the drawer,
the lock, the handle and power are absent.  **Do:** either drop the enumeration
("It keeps a store and draws a handful of surfaces; see `README.md`") or make it
right.  A count in a docstring is a maintenance liability; prefer the pointer.

### 7. Shipped units and help text carry stale comments

* `data/systemd/dosh-homescreen.service`: "Run `dosh home` again ... to hide it and
  get at your windows."  But `homescreen.do_activate` is *idempotent* -- it never
  hides (`dosh/homescreen.py:195-209`, and the docstring says so explicitly).
* `dosh/cli.py:986` -- the parser description is "a bare mobile shell: a bar, a
  notification centre, and a terminal."  It is the `--help` banner for the whole
  shell and lists a third of it.

**Do:** correct both to match behaviour.

### 8. The `tools/` references are to a different repo

`tools/screen-idle.py` is cited in `dosh/homescreen.py:10`, `dosh/cli.py:14`,
`dosh/cli.py:575`, `dosh/power.py:7` and `dosh/screen.py:4`, and
`tools/power-key.py` in `dosh/homescreen.py:10` -- but there is no `tools/` in this
tree, and `power.py` also cites `docs/FASTBOOT.md`, `scripts/60-rootfs.sh` and
`bin/pu`, none of which are here either.  These are the device *port*'s files.
They are not wrong, they are just unqualified, and the inconsistency
(`power-key.py` vs `screen-idle.py`) reads like a rename that only landed in half
the tree.  **Do:** pick one name for that daemon, and prefix the out-of-tree
references with the port ("the port's `tools/screen-idle.py`") so a reader knows
they will not find it by `git grep`.

---


## P2 -- punctuation and wiring

### 9. 62 vs 56: pick one number and one spelling

`homescreen.BAR_HEIGHT = 62` (used as the top margin of the homescreen, the
settings panel and the app drawer) and `config.jsonc` `"height": 62` are kept equal
by `tests/test_bar.py:119`.  That is good.  The `config.jsonc` comment block
(30 lines) still argues the 44 -> 56 -> 62 history and is the one place that
explains *why* 62, so keep it; the README is what needs the new number.  Consider
promoting `BAR_HEIGHT` to a single constant rendered into the config at
`bar.render_config` time, so there is one source and no test is needed to hold two
files in agreement.  (Lower priority -- the test already works.)

### 10. musl `%-d` in the date formats

`homescreen.DATE_FORMAT`, `lockscreen.DATE_FORMAT` and `store.relative_time` all
use `%-d` (drop the leading zero on the day).  That is a GNU `strftime` extension.
postmarketOS is musl, so **verify on the phone** that the homescreen does not print
a literal `%-d`; musl has carried the `_`/`-`/`0` padding modifiers since 1.1.19,
so this is very likely fine, but it is exactly the kind of thing that only shows on
the target and is invisible on the dev box.  If it is not fine,
`"{0} {1}".format(now.strftime("%A"), now.day)` is the portable spelling.

### 11. The systemd path may order the bar and the homescreen wrong

`dosh/cli.py:418-424` documents, with a measurement, that the homescreen **must**
map before the bar (within a layer, the last surface mapped is on top; started the
other way the bar is present and invisible).  `dosh session` honours that.  But:

```
data/systemd/dosh-homescreen.service:
  After=graphical-session.target dosh-bar.service
  Wants=dosh-bar.service
```

-- the homescreen unit *waits for* the bar.  If systemd is the runner, the
homescreen may come up second and get covered, which is the exact bug the comment
in `cli.py` says was fixed for `dosh session`.  **Do:** verify on the phone with
`dosh install --enable`; if it reproduces, invert the dependency (bar `Wants=` and
`After=` homescreen) or drop the ordering and let `dosh session` own it.

### 12. A linter, and a console-script entry point

There is no `pyproject.toml`, no `ruff`/`flake8`/`mypy` config, and no CI.  The code
is uniformly typed, docstringed and within 100 columns by hand, so a linter would
mostly *keep* it that way rather than reform it.  **Do:** add a minimal
`pyproject.toml` with `[tool.ruff]` (line-length, the rule set the tree already
satisfies) and a `[project.scripts] dosh = "dosh.cli:main"` entry point, so the
`dosh` console script the docs assume can actually be installed, and
`util.dosh_argv_prefix()`'s `python3 -m dosh` fallback becomes a fallback rather
than the norm.

### 13. Test hermeticity is weaker than the README claims

`README.md:220` -- "No display, no compositor and no session bus required."  True,
but **PyGObject is required**: eight test modules import dosh modules that
`import gi` at top level, so on a host without `gi` they fail to *load* (which is
what happened on the audit box).  **Do:** state the `gi` requirement in the README
Tests section, and consider making the few pure-function modules import-clean
(`theme.layer_enum` and the `layer_shell` helpers are already pure; the GTK import
there is only for typing).  A `skipUnless` guard on the GTK-dependent classes would
make the pure 222 runnable anywhere, which is what they already are.

---

## P3 -- the things the README still calls "deliberately missing"

These are flagged not because they are bugs but because three of them have quietly
shipped since the README was written, so the "deliberately missing" list is now
partly a "shipped" list.  Re-sort that section.

* **App switching.** Still the compositor's.  `dosh/focus.py` can *find* a window;
  nothing moves between two open ones.  A task switcher remains the highest-value
  unbuilt feature, and `focus.clients()` is the seam it would be built on.
* **Cellular.** `dosh/backends.py` still has no `Wwan` beside `Wifi`.  `Wifi` is the
  template: it is ~40 lines.
* **Volume/brightness.** Shipped, in `dosh/device.py` + Settings.  Move out of
  "missing."
* **A real lock.** Still a curtain; `DOSH_LOCK_COMMAND` still the escape hatch.
  Correct as documented.
* **Screen rotation.** Still the compositor's.  Correct.
* **Toasts.** Still absent, and `docs/ARCHITECTURE.md:187-197` already specifies the
  exact shape.  Leave off unless the owner asks.

---

## Suggested order of work

1. **P0.2** -- delete `return button`.  (one line, zero risk)
2. **P0.3** -- drop `body-markup` from `CAPABILITIES`.  (one line, one test)
3. **P0.1** -- decide `screen.py`: wire it onto the Display page and add
   `tests/test_screen.py`, or remove it.  (the only P0 that is real work)
4. **P1.4** -- rewrite the README front matter, tables and env table.  (highest
   reader value per minute spent)
5. **P1.5-1.8** -- ARCHITECTURE surfaces, `__init__`, the unit/help comments, the
   `tools/` qualifications.
6. **P2.12** -- `pyproject.toml` + a linter + the console-script entry point.
7. **P2.11** -- verify the systemd ordering on the phone; fix or document.
8. **P2.10** -- confirm `%-d` renders on musl; fix if not.
9. **P2.13** -- tighten the README's test-hermeticity claim; make the pure tests
   runnable with no `gi`.
10. **P3** -- re-sort "What is deliberately missing"; keep app switching and
    cellular as the honest next features.


## Status

Done, in the order it was worked, each as its own commit:

| Item | Commit |
| --- | --- |
| **started work** -- the uncommitted `_rejoin` Wi-Fi fix, verified and landed | `network: a saved Wi-Fi profile takes the password you type (P1)` |
| **started work** -- `screen.py` made real: tests added | `screen: the timeout file the port idle daemon reads, with its tests (P1)` |
| **started work** -- `screen.py` wired into Settings | `settings: the screen timeout, on the Display page (P1)` |
| P0.2 -- dead `return button` removed | `drawer: drop a return that could never run (P0)` |
| P0.3 -- `body-markup` capability dropped, pinned by a test | `notifyd: do not claim a markup capability the store strips (P1)` |
| P0.1 -- `screen.py` finished (tests + wiring, above) | -- |
| P1.4 -- README rewritten to match the shell | `docs: the README catches up with the shell it ships (P1)` |
| P1.5, P1.6 -- ARCHITECTURE surfaces, package docstring | `docs: name every surface, and stop keeping a count (P1)` |
| P1.7, P1.8 -- stale unit comment, `--help`, `tools/` qualifications | `dosh: the port files are the port, and one name for its daemon (P1)` |
| P2.11 -- systemd bar/homescreen ordering inverted | `systemd: the bar waits for the homescreen, so the bar maps on top (P2)` |
| P2.12 -- `pyproject.toml` for ruff + mypy | `meta: a home for ruff and mypy (P2)` |
| P2 extra -- non-layer-shell rules for the new surfaces | `compositor: fallback rules for the settings, lock and power surfaces (P2)` |

Still open, and all of them need the phone (they cannot be settled on a dev box):

* **P2.10** -- confirm `%-d` renders on musl.  musl has carried the padding
  modifiers since 1.1.19, so this is expected to be a no-op; if it is not,
  `"{0} {1}".format(now.strftime("%A"), now.day)` is the portable spelling.
* **P2.11** -- one `dosh install --enable` on the phone to confirm the bar comes up
  over the homescreen with the inverted unit ordering.  It mirrors the order
  `dosh session` already uses, but the units have not been run.
* **P2.12** -- the console-script entry point was deliberately *not* added: a wheel
  would ship a `dosh` that cannot find its own stylesheet (the data tree is placed
  by `dosh install`).  Packaging `data/` is a decision for the port, not a config
  line.
* **P3** -- unchanged: cellular and app-switching are the honest next features.


## After the plan: the battery, and a note on this dev box

Not on the list above -- asked for directly, and landed the same day:

* **The battery is dosh's now.**  `dosh/battery.py` + `dosh battery` + a waybar
  `custom/dosh-battery`, with a charging animation, a critical blink, a plug/unplug
  flash, and a colour per state.  It exists because waybar's own battery module
  *cannot* animate: its `rotate` turns text in 90-degree steps, and it has no way to
  cycle an icon.  See `docs/ARCHITECTURE.md`, "The battery, and why dosh draws its
  own".

About the machine this was developed on, so the next session does not re-derive it:

* **PyGObject is already present for the system interpreter.**  `/usr/bin/python3`
  (3.12) imports `gi`, GTK4 and Cairo; the whole suite runs there -- 514 tests, ~13 s,
  green.  The default `python3` on this box is the *conda* 3.14, which does **not**
  have `gi` (a 3.14 ABI cannot load the distro's 3.12 build), which is why the suite
  looks broken until you reach for `/usr/bin/python3`.  Run the tests with that, or
  `conda install -c conda-forge pygobject` to give the conda interpreter its own.
* **GTK4 layer-shell is not packaged for this box.**  `libgtk-layer-shell0` is
  installed but its `Gtk4LayerShell` typelib is not -- Ubuntu noble only ships
  `gir1.2-gtklayershell-0.1`, which is the *GTK3* namespace and useless to a GTK4
  program.  So `theme.layer_shell_available()` is `False` here and dosh runs its
  window-rules fallback; that is a tested path, and the phone (which has the real
  typelib) takes the other one.

## The motion foundation, and what it unblocks

The "make it feel smooth" pass, landed in four commits:

* **`dosh/anim.py`** -- one tween, on GTK's frame clock (`add_tick_callback`), with the
  five easing curves.  This is the enabler: every surface animates the same way, and
  the frames land on vsync instead of against it.  The lock screen was refactored onto
  it, so it is live rather than speculative.
* **`dosh/tokens.py`** -- the shape and motion vocabulary (radii, type, durations,
  curve names), with `tests/test_tokens.py` holding the stylesheet to it exactly as
  `test_palette.py` holds it to the palette.
* **CSS transitions** on everything a finger touches, so a hover and a press ease.
* **`data/compositor/hyprland-look.conf`** -- opt-in rounding, blur, spring curves and
  the workspace slide.  This is where a wlroots session's *broad* smoothness actually
  comes from; clients cannot do it for themselves.

### A switcher: the next surface, and its backend

A task switcher is the last thing the README calls missing, and most of the backend is
already there:

* `dosh/focus.py` parses `hyprctl -j clients` into `Window`s and raises one
  (`focus.focus`).  A switcher needs two more reads and one write, all `hyprctl`, all
  pure and testable the same way: `workspaces()` (`hyprctl -j workspaces`),
  `active_workspace()`, and a public `dispatch(*args)` -- which `focus._dispatch`
  already is, privately.
* The surface is a fourth `Gtk.Application` (`io.dosh.Switch`), `overlay` layer, the
  app drawer's shape: a grid of live windows, tap to `focuswindow address:0x…`.  With
  `dosh/anim.py` it scales in on `out_back` and fades its scrim for free.
* The gesture that opens it, Apple-y: a swipe up and *hold* on the bottom handle.
  `dosh/handle.py` already owns that strip and that drag, so the compositor has no say
  in it.

## The polish pass, in the order it was planned

Five items, and each is its own section above or below; this is the index.

1. **The switcher.**  `dosh/switcher.py` (`io.dosh.Switch`), on the backend that
   `focus.py` already had: `workspaces()`, `active_workspace()`, a public `dispatch()`,
   and `raise_window()` split out of `focus()` so a caller holding a `Window` does not
   have to find it again.  `dosh switch` and `dosh windows` join the CLI, the handle
   opens it with a longer swipe, and both compositor snippets bind `Super+Tab`.  Title
   grid, not previews -- pictures need screencopy.
2. **One place for the stream.**  `dosh/stream.py`: the broken-pipe guard and the
   send-on-change/heartbeat rule the pill and the battery had each grown by hand.  The
   battery's `Animator` stopped deciding *whether* to send; the pill lost a timer.  A new
   animated bar module is now a payload function and a loop.
3. **The surfaces that change now move.**  `anim.Appear` is the one arrival motion, used
   by the centre, the drawer and the switcher; the centre also gained an interactive
   dismissal from its header, with the threshold arithmetic pure and tested.
4. **Frosted sheets.**  `palette.aubergine_glass` (92%, so it still reads in daylight)
   for the two surfaces that sit *over* something, plus `layerrule` blur in the opt-in
   look snippet, with `ignorealpha` so the rounded corners do not glow.
5. **An appearance control.**  `dosh/appearance.py` stores the colour scheme and a
   reduce-motion switch; `palette.py` gained a light table with the same keys, so the
   stylesheet never moves; waybar's literal stylesheet is rewritten by key; GTK is told
   the same choice; and `tokens.duration` returns zero under reduce motion.  A Settings
   "Appearance" page drives it.

Still open, and honestly:

* **Window previews** for the switcher (screencopy).
* **A live theme broadcast.**  A scheme change applies to surfaces as they open; every
  surface watching `appearance.json` -- the way the centre watches the store -- would make
  it instant, and is the obvious next step if it is missed.
* **The light palette is unseen.**  Its contrast is checked (WCAG AA, both schemes) but
  nobody has looked at it on the phone.
## The gesture pass

Android's gesture navigation, in four commits:

1. **`dosh/gestures.py`** -- the four movements as pure functions, with every threshold in
   one table: `should_go_home`, `should_open_switcher`, `held_after_swipe` (recents),
   `should_quick_switch`, and `inward`/`should_go_back` (shared by both edges).  The
   numbers are a *system*, so they live together, and they are pure, so they are tested
   with no display.
2. **`dosh/handle.py` became the gesture edges** -- three thin `TOP`-layer strips in one
   application: the bottom bar, and one down each side.  Recents is now a real **hold** (a
   timer armed on `drag-begin`, asking only "has the finger travelled?" when it fires),
   with keep-going still there beside it; the sideways **quick switch** is checked before
   the upward home on release, because the more specific gesture wins.
3. **`dosh back` and `dosh switch last`** -- back leaves the topmost dosh surface, and
   otherwise asks the compositor to press Escape in the focused window; the quick switch
   asks Hyprland for `focuscurrentorlast` rather than keeping a second stack of dosh's own.
   `focus.send_key` and `focus.previous` are the two new primitives.
4. Docs, and `Super+Backspace` in both compositor snippets.

Deliberately *not* here:

* **A top-edge shade gesture.**  Android's swipe-down-from-the-top opens the shade; on dosh
  the top of the screen belongs to waybar, whose own modules are tappable, and a strip over
  them would fight the bar for every tap.  The pill is the affordance instead.
* **A back affordance while dragging.**  Android peeks an arrow out of the edge as you
  drag; dosh's edges are invisible input regions, and an arrow is the first piece of chrome
  this shell would own for a gesture nobody needs telling twice.
* **A gesture-animation.**  The back swipe does not yet preview anything in real time
  (grab the previous window alongside the finger); the gesture decides on release.

## Window previews, and the switcher

The switcher's cards now carry pictures, and the first finding shaped the whole design:
**a client cannot photograph another window.**  The wlroots screencopy protocol copies an
output, or a region of one, and has no per-toplevel request; `grim`'s own documentation
answers "grab this window" by handing the compositor's rectangle to `grim -g`, and dosh does
exactly that.  So a preview is a photograph of the *screen* at the window's address: correct
for a window you can see, and wrong for one you cannot -- which is why a window on another
workspace is never photographed and keeps its title card.

What landed:

* **`dosh/focus.py`** -- `Window` gained `at` and `size`.  They are *layout* coordinates,
  which is what `grim -g` wants, so no scale arithmetic exists anywhere in the path.
* **`dosh/previews.py`** -- the geometry, the four checks that decide whether a window can
  be photographed at all, the command line, and a clear/prepare pair.  Stdlib only, with the
  tool as a `run=` seam, so all of it is tested with no compositor and no screen.
* **`dosh/switcher.py`** -- a picture on each card, captured *before* the surface is mapped
  (or the grab photographs the switcher), with `capture=False` on the refresh that follows
  closing a window, and the files deleted the moment it closes.
* **`grim`** joins the needs table in the README; `DOSH_PREVIEWS=0` turns the photographing
  off entirely, and `DOSH_PREVIEW_COMMAND` is the door for a tool dosh does not know.

Still open on this one:

* **A hidden window cannot be pictured**, by construction, until a compositor offers
  per-toplevel capture to clients -- `ext-image-copy-capture` is the protocol that would do
  it, and Hyprland does not implement it yet.  The fallback is the title card, on purpose.
* **The capture blocks the switcher's arrival.**  Six grabs are six processes, and they
  happen before the surface is mapped, so the switcher appears after them.  Capturing on a
  worker and applying previews as they land is the refinement, and it needs the switcher to
  be invisible to the camera while it waits -- a small protocol of its own.
* **No live drag preview** for the back gesture (see the gestures section above).

## The battery stops being ASCII

The battery shipped as `[###--] 76%` and that was a debug string, not an instrument.  Two
faults, and both are fixed:

1. **It assumed glyphs instead of asking.**  `dosh/fonts.py` now asks fontconfig the two
   genuinely different questions -- is a *patched* font installed (a family-name fact), and
   can *some* font draw this codepoint (a charset fact) -- and `dosh/battery.py` picks the
   best of four tiers it can actually render: a Nerd Font icon ladder with a bolt, a
   two-colour cell gauge (`▮▮▮▯▯`), block elements, or ASCII.  A missing glyph is a tofu box,
   which is the one thing a shell must never show, so nothing is assumed.
2. **It could only be one colour.**  Waybar's stylesheet can colour a module *as a whole*,
   so a bar coloured by CSS is a bar of one colour -- five identical cells.  The gauge is now
   **markup**: the filled part in the state's colour, the empty part receding behind it, the
   number a third, dimmer colour.  It is the two-tone that makes it read as an instrument.

And one reading of an old flag had to change for any of it to reach the phone: this session
sets `DOSH_BAR_ASCII=1`, so the battery stayed ASCII no matter what the fonts could do.  That
flag exists because the phone's fonts have no *Nerd Font* glyphs -- and cells are not Nerd
Font glyphs -- so it now drops the icon ladder and nothing else.  `DOSH_BAR_PLAIN=1` is the
new, explicit way to demand the bracket bar.

## The font dosh installs for itself

Asked for directly: "make it auto install the nerd fonts if not found when dosh opens".  The
finding that shaped it: the right thing to install is **not** a patched text font but the Nerd
Fonts **Symbols-only** asset, because its own README says it is meant to be used as a
fontconfig fallback -- so it adds the glyphs a shell needs without changing how the phone's
text looks, and it is 3 MB rather than 20.

`dosh/fonts.py` now installs it: pinned release *and* sha256 (verified against the real archive,
`fdca3682…`, before any of this was written), unpacked **by name** so a zip cannot choose where
its files land, into `$XDG_DATA_HOME/fonts` plus a fontconfig snippet, with no root and no
package manager.  It runs when dosh *opens* -- a daemon thread in the two always-on processes,
the notification daemon and `dosh session` -- and it deliberately does nothing in three of its
four cases: a patched font is already installed, the owner set `DOSH_FONTS=0`, or an attempt was
made in the last day (the stamp records the *attempt*, so a phone that booted offline does not
refetch on every bar restart).

`dosh fonts` says what is there; `dosh fonts install` does it by hand; `dosh doctor` reports it.

**One thing to know on this phone.**  Its session sets `DOSH_BAR_ASCII=1`, which stops dosh using
*Nerd Font* glyphs -- so even after this installs, the battery stays on the drawn-cell tier and
the bar's buttons stay words.  That flag's reason is "this phone has no Nerd Font", and dosh has
now fixed that: dropping the flag is what turns the icon ladder on.

## And the one thing that has not changed

**None of this has been watched.**  There is no compositor on the machine this was written
on, so the animations, the blur, the gesture thresholds, the overlay layer rules and the
lighter palette have all been *reasoned about* and *tested* -- every threshold has a test,
both stylesheets parse, every verb answers -- but not one of them has been seen moving on a
phone.  The first session with the phone in hand is the real review, and the thresholds
(`dosh/gestures.py`, `dosh/tokens.py`, `dosh/palette.py`) are where to start adjusting.




