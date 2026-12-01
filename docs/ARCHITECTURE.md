# How dosh fits together

The surfaces, one store, and a rule about who may write it.

```
                  org.freedesktop.Notifications          io.dosh.Shell
   applications ──────────────────────────────► dosh notifyd ──────────┐
   notify-send                                            │            │
                                                          │ writes     │ mutate
                                          ┌───────────────▼────────┐   │
                                          │  notifications.json    │◄──┤
                                          │  (~/.local/state/dosh) │   │
                                          └───────────────┬────────┘   │
                                    monitor + 3s poll     │            │
                        ┌─────────────────────────────────┴───┐        │
                        ▼                                     ▼        │
                  dosh notify watch                      dosh notify toggle
                  (waybar custom module)                 (the centre) ─┘
```

## The store is the source of truth

`dosh/store.py` owns `~/.local/state/dosh/notifications.json`. Everything else —
the daemon, the CLI, the centre — is a client of that file, and every mutation
takes an exclusive `flock` on `notifications.json.lock` first, re-reads the file,
applies one change, and writes it back atomically (`write temp` → `fsync` →
`rename`). Two consequences worth stating:

* `dosh notify pin 3` is safe while the daemon is running, and the daemon's
  in-memory view is only ever a cache: it re-reads before every change, so a CLI
  edit cannot be clobbered.
* Nothing has to be running for dosh to be correct. With no daemon, reads hide
  notes whose time is up (reads must not write); with a daemon, the same notes
  are reaped for real and clients get `NotificationClosed`.

The store is stdlib-only, which is why it has the most tests: 34 of them, with no
D-Bus, no display and no bus.

## Why there are two D-Bus interfaces

* `org.freedesktop.Notifications` on `/org/freedesktop/Notifications` is the
  public spec. dosh implements `Notify` (with `replaces_id`, urgency,
  `transient`/`resident` hints, and expiry), `CloseNotification`,
  `GetCapabilities`, `GetServerInformation`, and emits `NotificationClosed` and
  `ActionInvoked`.
* `io.dosh.Shell` on `/io/dosh/Shell` is private to dosh: `Count`, `Dismiss`,
  `SetPinned`, `InvokeAction`, `Clear`, `Ping`. It exists because the centre and
  the CLI must mutate *through the daemon* when it is running — only the daemon
  may emit the spec's signals, and only it can decide that a tap on a
  notification body means "invoke the default action, then close it".

`ipc.authority(store)` returns the daemon's proxy when the bus name is owned and
the store object otherwise, so callers never branch on it.

The daemon asks for `ALLOW_REPLACEMENT` always, plus either `REPLACE` (with
`--replace`) or `DO_NOT_QUEUE`. That is what makes `systemctl --user restart
dosh-notifyd` and `dosh notifyd --replace` work, and it is why the error message
can name the process in the way:

```
dosh: org.freedesktop.Notifications is already owned by mako (pid 4135);
      use `dosh notifyd --replace` to take over
```

Displacement is a two-way street in D-Bus: a `--replace` daemon can only take the
name from an owner that also asked for `ALLOW_REPLACEMENT`. dosh always does;
mako and friends may not, in which case the message says so and you stop them
first.

## How the pill updates

Waybar's custom modules stream: a script that does *not* exit has each line it
prints become the module's data. So `dosh notify watch` prints one JSON line
immediately and another whenever the store changes, and the badge is never
polled.

Two details that are easy to get wrong, and are both load-bearing:

* `exec-on-event` is set to `false` in `data/waybar/config.jsonc`. Its default is
  `true`, which would re-run the script after every click — and since this script
  never exits, every tap would leak another watcher.
* The command is injected as `@DOSH@` and rendered per *argument*
  (`bar.dosh_command`). Quoting the whole string produced
  `'/usr/bin/python3 -m dosh' notify watch`, and the shell then looked for a
  program whose name contains spaces. `tests/test_bar.py` keeps that fixed.

Changes are noticed by a `Gio.FileMonitor` on the *directory* (atomic saves
rename a temp file in, so a monitor on the file itself would miss them), plus a
3-second poll as a safety net for filesystems where directory monitoring is not
available. Both funnel into one debounced callback.

The rules of a stream like this -- send a line when it changes, re-send it on a
heartbeat so a waybar that went away is noticed, and stop when the pipe breaks -- live
in `dosh/stream.py`, because the battery (`dosh/battery.py`) streams the same way and
had grown its own copy of all three.  A new animated bar module is now a payload
function and a loop.

## Two schemes, one stylesheet

`dosh/palette.py` holds two tables, and they have exactly the same keys.  That is the
whole of the theming: every rule in `data/gtk/dosh.css` says `@dosh_fg` and never
`#f6eef3`, so a scheme is a table the stylesheet is built against and the CSS does not
move at all.  `dosh/appearance.py` -- a small JSON file, `screen.json`'s twin -- stores
which one, and a surface reads it when it builds its stylesheet.

One file cannot join in, and it is handled its own way: `data/waybar/style.css` is parsed
by waybar with a bare `GtkCssProvider` and cannot use `@define-color`.  It holds the
canonical (dark) values, and `dosh.bar.style_text` rewrites them by *key* when it renders
the config -- so the file a user may edit stays the dark reference, and
`tests/test_palette.py` keeps it honest.  The compositor's own colours are the
compositor's; `hyprland-look.conf` is the opt-in for those, and dosh does not touch them.

The honest limitation: a scheme change applies to surfaces *as they open*.  Each dosh
surface is its own process and builds its stylesheet at startup, so the settings panel
re-themes itself on the spot (it replaces the CSS provider it installed), and says out
loud that the others will follow the next time they open.  A live broadcast is possible --
every surface would watch the appearance file exactly as the centre watches the store --
and is the obvious next step if it is ever missed.

The light table is shipped without ever being *seen* on this machine, so the one quality
of it that is checkable arithmetic is checked: `tests/test_palette.py` asserts the WCAG
contrast of the ink against the ground in **both** schemes (4.5:1, the AA floor for body
text), which is what stops an unseen palette from being an unreadable one.

## The battery, and why dosh draws its own

`dosh/battery.py` reads `/sys/class/power_supply` and streams a waybar *custom*
module -- the pill's shape, not waybar's `battery` module.  The reason is the
animation: waybar's own battery has a `rotate` option, but it turns the *text* in
90-degree steps; it cannot cycle an icon, so a charging phone could not look like it
was charging and a nearly-empty one could not blink.  dosh has no such limit: it
emits a JSON line every half-second, and the lines *are* the animation.

It is font-safe by construction, which matters more here than anywhere: this phone
has no Nerd Font (the bar runs `DOSH_BAR_ASCII=1`), so the bar is five block
elements, and ASCII mode swaps them for `#`/`-`.  Nothing in the readout is a glyph
only a patched font has -- that is the difference between an animation and a row of
tofu.

| state | when | how it looks |
| --- | --- | --- |
| `charging` | on the cable, taking charge | the bar fills and empties on a loop, orange |
| `full` | charged, still on the cable | a full bar, orange |
| `plugged` | on the cable, not charging (a charge cap, a hot cell) | quiet, secondary colour |
| `discharging` | on battery | the honest fraction of the bar |
| `warning` / `critical` | ≤20% / ≤10% while discharging | soft orange, then an orange blink |

Two details, both about honesty.  Warning and critical are only added while
*discharging*: a phone on a cable at 4% is being charged, and blinking at the one
moment the owner already acted is crying wolf.  And the plug/unplug flash fires on
*plugged-ness*, not on the state -- charging → full is a change of state but not
something the owner did, so it must not flash.

The glyphs are *probed* rather than assumed, because a missing glyph is a tofu box and
that is the one thing a shell must never show.  `dosh/fonts.py` asks fontconfig two
different questions -- is a *patched* font installed (a family-name fact), and can *some*
font draw this codepoint (a charset fact) -- and the battery then picks the best of four
tiers it can actually render:

| tier | glyphs | what it takes |
| --- | --- | --- |
| `nerd` | an icon ladder (empty → full, plus a bolt while charging) | a Nerd Font |
| `cells` | `▮▮▮▯▯` -- solid cells with *outlined* empties | U+25AE in some font |
| `blocks` | `████░` | U+2588 in some font |
| `ascii` | `[####-]` | nothing: the floor |

The colour is **markup**, not CSS, and that is the change that made the battery stop
looking like a string: a gauge has a filled part and an empty part, and a stylesheet can
only colour a module as a whole.  `DOSH_BAR_ASCII=1` drops the *patched* tier only -- its
reason is a machine with no Nerd Font, and the cells are not Nerd Font glyphs, so the
battery is not punished for a font problem it does not have.  `DOSH_BAR_PLAIN=1` is how to
demand the ASCII floor outright.

Nothing here imports gi: the watch loop is a plain `sleep`, not a `GLib` one, so the
whole module (the reading, the drawing, and the frame arithmetic in `Animator`) is
testable with no display, no bus and no battery -- a scratch directory stands in for
sysfs.

## The font it installs for itself

dosh draws glyphs a phone may not have, and the honest fix is to *have* them: when no Nerd Font
is found, dosh installs one.  `dosh/fonts.py` fetches the Nerd Fonts **Symbols-only** asset --
the glyphs alone, meant to be used as a fontconfig fallback, so it *augments* whatever text
font is already there instead of replacing it, and it is 3 MB rather than a family's 20.

Four decisions, each one a thing this kind of feature gets wrong:

* **Pinned, not latest.**  A version *and* a sha256, checked before anything is unpacked.  This
  installs software on somebody's machine without asking twice, so what it installs has to be a
  fact rather than a moving target.
* **Unpacked by name.**  The files are read out of the archive *by name*, so a zip cannot
  decide where its contents land, and a release that changed shape is a refusal rather than a
  half-install.
* **In the background, and once.**  The daemon and `dosh session` -- the two processes that are
  always there when dosh opens -- start it on a thread, and a stamp file means a phone that
  booted offline does not refetch three megabytes on every bar restart.  A font is never worth
  holding up a shell, so nothing ever waits for it.
* **Into the *user's* fonts.**  `$XDG_DATA_HOME/fonts` plus a fontconfig snippet under
  `$XDG_CONFIG_HOME/fontconfig/conf.d`.  No root, no package manager, no `sudo`: a shell that is
  a *client* has no business installing system packages, and it does not need to.

`DOSH_FONTS=0` turns all of it off; `dosh fonts` says what is there.

## Layer shell is optional, and measured

Everything that draws goes through `theme.configure_layer`, which returns
`False` when gtk4-layer-shell is not installed. The centre and the homescreen
then become ordinary windows, and `data/compositor/*.conf` places them:

| Surface | With layer shell | Without |
| --- | --- | --- |
| centre | `Layer.OVERLAY`, anchored top/left/right, `exclusive_zone = -1` | floating 412×700, centred |
| homescreen | `Layer.TOP`, all edges, `exclusive_zone = -1` | full-screen |

The app ids in those rules (`io.dosh.Homescreen`, `io.dosh.Panel`) were read back
from the compositor with `hyprctl clients`, not guessed.

The centre and homescreen are `Gtk.Application`s, so `dosh notify toggle` and
`dosh home` reach the *running* instance over D-Bus and toggle it, rather than
starting a second copy. Hiding, not destroying, the window keeps reopening
instant.

## The homescreen refreshes off the main loop

Reading NetworkManager and BlueZ means blocking D-Bus calls.
`Homescreen._run_async` runs them on a thread and applies the result with
`GLib.idle_add`, so a stalled bus can never make a tap feel dead. The 5-second
tick only does work while the window is visible; the homescreen is hidden
whenever you are in the terminal.

Sizes matter more than they look: the tiles' and cards' labels are all
ellipsised, because an un-ellipsised label makes the window's *minimum* width the
sum of its longest words — which is how the first version of the homescreen ended
up 616px wide on a 412dp screen.

## Motion: one tween, on the frame clock

Until the animation pass, dosh had exactly one animated thing -- the lock screen's
swipe, which hand-rolled a `GLib.timeout_add` loop and its own cubic curve -- and every
other surface appeared and vanished instantly.  `dosh/anim.py` is the fix: `Tween`
moves a value from A to B over a duration, eased, and that is the whole vocabulary
every surface animates with.

Two decisions, and both are why it feels different from a timer:

* **The frame clock, not `GLib.timeout_add`.**  A wall-clock timer fires on an interval
  that has nothing to do with the display, so its frames judder against the
  compositor's.  `Gtk.Widget.add_tick_callback` hands you the frame clock's own time
  and calls back once per frame, on vsync.
* **The origin is the first frame, not the construction.**  A tween built just before a
  frame must not be born part-way through itself, or the first thing it animates jumps.
  (There is a test for exactly this.)

The curves and the arithmetic are pure, so they are tested with no display; `Tween`
drives anything with an `add_tick_callback`, so a fake widget tests that too.

`anim.Appear` is the one motion a surface uses to *arrive* -- a fade and a small lift --
and the centre, the drawer and the switcher all use it, so they read as one shell
rather than three apps that happen to share a wallpaper.  The centre also has an
interactive dismissal: drag the sheet's header down and let go, and it either closes or
springs back.  The header, not the whole sheet, because the sheet is a scroller and a
drag on a scroller is a scroll; and the threshold arithmetic (`panel.should_dismiss`)
is pure, like the lock screen's swipe.

**Reduce motion** is honoured at the source rather than at each call site:
`dosh/tokens.duration` returns zero when the switch is on, so every tween lands on its
first frame, and `theme.apply_gtk_preferences` turns GTK's own animations off to match.
The surfaces still *arrive* -- they just do not travel, which is exactly what someone who
asked for less motion wants to stop seeing.

The *numbers* live in `dosh/tokens.py`, beside the radii and the type scale -- the
durations and the allowed curve names, so "how long does a thing take" has one answer
for the whole shell.  `tests/test_tokens.py` holds `data/gtk/dosh.css` to the same
table: every `border-radius`, every `font-size` and every `transition` duration must
be a token value, which is the guard `test_palette.py` already puts on colours.

For the compositor's own motion -- surface map/unmap, the workspace slide, blur,
rounding -- there is `data/compositor/hyprland-look.conf`.  It is opt-in, because it
sets *global* session values, and dosh does not silently restyle a session it did not
configure.

## The palette, and the drift test

`dosh/palette.py` holds every colour. GTK gets them as `@define-color` prepended
to `data/gtk/dosh.css` at load time, so the stylesheet is readable and has no
literals at all. Waybar parses its stylesheet with a bare `GtkCssProvider` and
cannot use variables, so `data/waybar/style.css` holds literals — and
`tests/test_palette.py` fails if any of them is not a palette value, comments
included (the colour table at the top of that file is a copy of the palette and
has to stay honest).

One entry is translucent rather than a hex: `aubergine_glass`, the ground of the two
surfaces that sit *over* something -- the notification centre's sheet and the power
card.  It is 92% opaque, which reads as solid in daylight and still gives the
compositor's blur a hint to work with.  The blur itself is in
`data/compositor/hyprland-look.conf`, because it is a global session setting and dosh
does not silently restyle a session it did not configure.

## The lock screen is a curtain, and says so

`dosh/lockscreen.py` is a fifth surface and the smallest of them: a layer
`OVERLAY` window anchored to every edge, carrying the clock, the date, and a
chevron. It is a `Gtk.Application` (`io.dosh.Lockscreen`) for the same reason the
centre and the homescreen are — `dosh lock` reaches the *running* instance and
toggles it, so the Lock tile cannot end up with two curtains stacked.

Three choices worth the words:

* **No password.** The phone this was written for has no keyboard; an on-screen
  keyboard cannot type into a surface that has grabbed the keyboard for itself;
  and a lock screen that asks for something the user cannot produce is a brick
  with a clock on it. Swiping up is the whole interaction, and the curtain is
  honestly documented as a curtain rather than a lock.
* **`keyboard_mode="exclusive"`**, not `"none"`. A curtain that leaves the
  keyboard with whatever is underneath it is not a curtain. (The homescreen is
  the opposite case and uses `"none"`: it is a launcher, and nothing should be
  typed into it.)
* **One gesture, and its own arithmetic.** A `GtkGestureDrag` moves the content
  and reports its offset on release; `travel()` and `should_unlock()` turn that
  into a decision, and both are pure functions so the gesture is testable without
  a compositor. Adding a `GtkGestureSwipe` alongside it was the first attempt and
  it lost the release to the drag tracker.

`DOSH_LOCK_COMMAND` bypasses all of it: when it is set, `dosh lock` runs that
program and never raises the curtain, so `swaylock -f` / `gtklock` remain one
environment variable away.

## The handle, and the two layer facts that bite

`dosh/handle.py` is the smallest surface dosh has: a 16px strip anchored to the
bottom edge, holding a 132px pill. A swipe up (36px) or a tap runs `dosh home`.
It exists because of what a full-screen terminal does to a phone with no
decorations and no launcher: without it, the only way out of ptyxis is a
keyboard, and the phone is a one-way door that a thumb cannot open.

Two facts about layer surfaces were learned the hard way on the phone, and both
are now encoded in the code:

* **Within a layer, the surface mapped last is on top.** The bar and the
  homescreen are both `Layer.TOP`, so `session_children` starts the homescreen
  *before* the bar (`["notifyd", "home", "bar", "handle"]`). Started the other way
  round the bar is present, correct and invisible — measured, then fixed.
* **An exclusive zone is not honoured between two surfaces in the same layer.**
  The bar reserves nothing on purpose (`"exclusive": false` in
  `data/waybar/config.jsonc`: a window's rounded top corners have to sit *behind*
  the bar, not below it), so the homescreen reserves the bar's height itself as its
  top margin (`homescreen.BAR_HEIGHT` — 56, the same number the waybar config
  carries, with a test that fails if the bar's configured height and that constant
  drift apart). The lock screen deliberately keeps *no* margin: a curtain covers
  the bar too.

The shape is already there, which is why it was left out rather than half-done: a
toast window built like the centre's (`theme.configure_layer` with
`anchors=("top",)`, `exclusive_zone=-1`, `keyboard_mode="none"`), shown by the
daemon when a note arrives (unless `hints["transient"]` says not to keep it),
hidden by a `GLib.timeout_add` armed at `note.expires_at`, and tapping it runs
`dosh notify toggle`. The daemon already runs a GTK-capable main loop, so nothing
structural is missing; what is missing is one more window, one more timeout, and
a test that a toast appears once and dies on schedule. The reason to pause is
taste: the pill already tells you, and a phone that interrupts a terminal with a
rectangle is the thing dosh was written to avoid. Make it opt-in
(`dosh notifyd --toasts`) rather than default.

## Settings, and a value that is not dosh's

`dosh/settings.py` is a `Gtk.Application` (`io.dosh.Settings`), a `top`-layer
surface below the bar with `keyboard_mode="on-demand"` -- the one dosh surface that
takes text, because a WPA password has to be typed and a surface that refuses the
keyboard makes a secured network unreachable.  A `Gtk.Stack` holds a main page and a
page behind each entry (Network, Bluetooth, Sound, Display, About): the first
version drew both lists on one scroll, and 14 networks are taller than a phone, so
anything added later would have landed below the fold.  Every backend call runs on a
worker thread, and a slider only *schedules* its apply, so a drag is one `wpctl`
call rather than a hundred.

The Display page carries two values that come from two different places.
Brightness is `dosh/device.py` (sysfs, best-effort).  The **screen timeout** is
`dosh/screen.py`, and it is not dosh's to keep: dosh does not darken the screen --
the port's `pu-screen` daemon does -- so the panel writes
`~/.config/dosh/screen.json` and the daemon re-reads it.  That file is the contract
between two processes, and its shape is the whole of it: one integer in seconds, `0`
meaning never, a missing or unreadable file meaning "no opinion" (the daemon's own
60 s, its fallback), and never a reading of rubbish that leaves an OLED on forever.

## The app drawer

`dosh/appdrawer.py` (`io.dosh.Apps`) is the one place a shell of six tiles was
always going to lose: an installed program with no tile is an invisible program.  It
is a `top`-layer surface below the bar -- so the pill, the keyboard and home stay
reachable while it is up, which is the difference between a drawer and a modal --
and it rebuilds its grid from the desktop-entry database every time it is raised.
The discovery is `dosh/apps.py`, stdlib-only, honouring `$XDG_DATA_HOME` shadowing
exactly as a GNOME or phosh session does.  `dosh home` closes the drawer by
activating its `close` *action* over D-Bus, because activation is a message: a flag
set in the client process never reaches the instance that owns the window.

## The switcher

`dosh/switcher.py` (`io.dosh.Switch`) is the app drawer's twin, and it exists for the
same reason the drawer does: a phone whose shell is six tiles makes an installed
program invisible, and a phone with no keyboard makes an *open* program unreachable.
It is an `overlay` surface with a scrim, a `Gtk.FlowBox` of cards, and -- the one part
that is not a re-run of the drawer -- a tap that calls `focus.raise_window`, which
focuses the window *and* shows the workspace it lives on, because Hyprland's
focuswindow does not change which workspace is on screen.

The backend is all in `dosh/focus.py`, and it is pure: `clients`, `workspaces`,
`active_workspace`, and a now-public `dispatch`.  The grid is rebuilt from a snapshot
every time the sheet opens, so a window opened a second ago is already on it.

It arrives with a fade and a lift, driven by `dosh/anim.py` like everything else, and
the gesture is the handle's: swipe up for home, swipe up *further* for the switcher --
one drag, two distances, no timer and no second gesture grammar to learn.

### The pictures on the cards

`dosh/previews.py`, and the first thing to say about it is what a client *cannot* do: the
screencopy protocol copies an output, or a region of one, and has no per-toplevel request in
it.  `grim`'s own documentation says as much, and answers "photograph this window" by
handing the compositor's rectangle to `grim -g`.  dosh does the same, so **a preview is a
photograph of the screen at the window's address** -- right for a window you can see, and
wrong for one you cannot.  A window on another workspace is therefore not photographed at
all, and its card is the title card the switcher shipped with.  The grid is honest about that
rather than blank.

Three details, each one a way screenshots go wrong in practice:

* **Capture before showing.**  dosh's surfaces are layer surfaces *on top*, so a grab taken
  after the switcher is mapped photographs the switcher.  `do_activate` fills first and shows
  after, and the refresh that follows closing a window passes `capture=False` for the same
  reason.
* **The coordinates need no arithmetic.**  `grim -g` wants *layout* coordinates, which is
  exactly what `hyprctl` reports; the only scale in play is `-s 1`, which keeps a 2x phone
  from writing four times the pixels for a card 168 wide.
* **A crop, not a squeeze.**  A phone window is taller than a card is wide, so the region
  taken is the window's *top*, cut to the card's aspect: the title, the tab, the prompt.  GTK
  then has nothing to scale or clip, because the picture is already the shape of the hole it
  goes in.

And the privacy of it, which is the reason the details are worth this much prose: previews
live under the *state* directory with `0700`, are capped at `MAX_PREVIEWS` (each one is a
process and the switcher waits for them), and are deleted the moment the switcher closes.  A
screenshot of somebody's terminal left in `~/.local/state` is not a cache, it is a leak.
`DOSH_PREVIEWS=0` stops the photographing entirely, for an owner who would rather the shell
did not look.

## The gestures, and why they are arithmetic

Android's gesture navigation is four movements, and `dosh/gestures.py` is all four as plain
functions: swipe up for home, swipe up and *hold* for recents, flick sideways along the bar
for the last window, and swipe in from either edge for back.  The thresholds live in one
table because they are a *system* -- a phone whose back edge needs 40px on one side and 90
on the other is a phone nobody can learn -- and because they are the part worth testing,
which is why they are pure and `tests/test_gestures.py` is what pins them.

`dosh/handle.py` is the surface, and it owns **three** strips in the layer `TOP`: the
bottom bar and one down each side.  Being a client rather than the compositor is the whole
reason the side strips exist: an edge swipe can only be heard by a surface that covers the
edge, so a 20px column on each side belongs to dosh and not to the window under it --
exactly the inset Android charges, for exactly the same reason.  They have no chrome: no
pill, no border, nothing to see, because Android shows nothing either.

Two details are load-bearing in the code:

* **The hold is a timer, not a distance.**  Android's recents is *swipe up and hold*, so a
  `GLib.timeout_add` armed on `drag-begin` fires once after `HOLD_MS` and asks the only
  question left -- has the finger travelled up? (`held_after_swipe`).  The "swipe further"
  threshold is still there beside it as a faster route to the same place.
* **Sideways is checked before upward** on release, because a flick along the bar that also
  drifts up must not read as "home": the more specific gesture wins.

`dosh back` is the one gesture whose *meaning* needed a decision, and it is deliberately two
things in order: leave the topmost dosh surface if one is open (the centre, the drawer,
Settings, the switcher), and otherwise ask the compositor to press Escape in the focused
window -- which is what a program with no back protocol understands.  dosh is a shell, not a
window manager, and a back that invented a fifth meaning would be worse than one that
honestly does nothing.

## The power modal

`dosh/power.py` (`io.dosh.Power`) is an `overlay` surface anchored to every edge: a
scrim, and three squares -- reboot, power off, bootloader.  It is opened by
*holding* the power button (the port's `tools/screen-idle.py` watches `KEY_POWER`),
and nothing in it reads the button itself.  The two systemd squares are a plain
`systemctl` (polkit grants an active session reboot/power-off with no prompt); the
bootloader square will usually *fail* on this image, so its failure says why -- the
BCB write in the port's `docs/FASTBOOT.md` needs root -- rather than looking like a
button that worked.


