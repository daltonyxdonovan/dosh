# dosh

A bare mobile shell for a phone that is really a terminal.

phosh is a GNOME session wearing a phone costume. dosh is the opposite: a small
set of surfaces that stay out of the terminal's way.

1. **A top bar** — waybar, 62px, deep Ubuntu aubergine. Tall enough to cover the
   camera punch-hole, with the clock and the battery held clear of the panel's
   rounded corners. The battery is the one module dosh draws itself
   (`dosh/battery.py`), so it can animate: it fills while charging, turns Ubuntu
   orange, blinks when it is almost dead, and marks the beat a cable goes in or out.
   It is drawn with the best glyphs the fonts can *actually* do — a Nerd Font icon
   ladder, or a two-colour cell gauge (`▮▮▮▯▯`), or block elements, and plain ASCII
   only when nothing else can be drawn at all.
2. **A pill in that bar** that opens the notification centre, where you can
   **pin** a notification (it stays, and never expires) or **dismiss** it.
3. **A notification server**, because something has to be
   `org.freedesktop.Notifications`, and it should be the thing drawing the pill.
4. **A homescreen** whose entire job is: launch ptyxis, raise the keyboard, open
   the app drawer and Settings, show Wi-Fi, Bluetooth and the live traffic counters,
   and get out of the way of the terminal.
5. **An app drawer** — every application on the machine, as a grid of icons,
   discovered from the desktop entries each time it opens. It is the one thing
   dosh added after deciding it did not need a launcher: a phone whose shell is six
   tiles makes an installed program an invisible program, and the fix for that is a
   drawer, not a folder of favourites.
6. **A settings panel** — the Wi-Fi networks a switch cannot choose and the
   Bluetooth devices it cannot pair, plus volume, brightness, the screen timeout, the
   colour scheme, a reduce-motion switch and an About page. A phone running dosh alone
   has no phosh, so it has no settings app either; a radio that can be switched on and a
   network that cannot be picked is a switch that leads nowhere.
7. **A lock screen** — the clock, the date, and *swipe up to open*. A curtain,
   not a password box: the phone it was written on has no keyboard, and one that
   asks for a password it cannot receive is a brick with a clock on it.
   `$DOSH_LOCK_COMMAND` hands the job to a real session locker when you want one.
   Nothing on the homescreen raises it — **the power button does** (see below).
8. **Android's gesture navigation** — three thin edges dosh owns: swipe up from the
   bottom bar (or tap it) for home, swipe up and *hold* for recents, flick sideways
   along the bar to jump back to the last window, and swipe in from either side edge for
   back. It is what keeps a full-screen terminal from being a one-way door, and it is the
   one gesture grammar a phone's owner already has in their thumb.
9. **A power modal** — reboot, power off, and a way into the bootloader, opened by
   *holding* the power button. Without it the only ways off a running session were a
   terminal (`systemctl reboot`) or the PMIC's own ~10 s hard power-off.
10. **A switcher** — a grid of the windows already open, for the one thing a phone
    with no keyboard could not do at all: move between them. Each card carries a picture
    of what that window is showing, where a client is allowed to take one. Swipe up on
    the handle and keep going, or `dosh switch`.

No window switcher, no dock, no widgets. On a Pixel 8 running a wlroots compositor
(Hyprland, sway, labwc, dwl), that is enough to live in a terminal with a shell that
stays out of the way.

```
┌──────────────────────────────────────────────┐
│ 20:18                     ⌂  ⌨  🔔 2   ▮ 76% │   waybar
├──────────────────────────────────────────────┤
│  20:18                                ⚙      │
│  Friday 20 November                          │
│  ┌────────────────────────────────────────┐  │
│  │  >_  Terminal                          │  │  ← ptyxis
│  └────────────────────────────────────────┘  │
│  [ 🔔 Notifications ]  [ ⇅  TX 3.7M RX 12K ]  │
│  [ 📶 Wi-Fi    On   ]  [ ᛒ Bluetooth   On  ]  │
│  [ ▦ Apps                                  ]  │
│  dosh                                        │
└──────────────────────────────────────────────┘
```

Tapping 🔔 drops the centre over the homescreen: pinned first, then recent, each
card with a pin and a dismiss button. Nothing else is clickable.

## Quickstart

dosh is a normal Python program: no build step, no daemon framework, no compiled
parts. From a checkout:

```sh
./bin/dosh doctor            # what is present, what is missing, and why
./bin/dosh install --systemd # config, stylesheet and units into ~/.config
./bin/dosh session           # daemon + bar + homescreen, stopped together
```

`dosh session` is the simplest way to run it. With the systemd units instead:

```sh
systemctl --user enable --now dosh-notifyd dosh-bar dosh-homescreen
```

Then post a notification and watch the pill:

```sh
dosh notify add "hello" "the pill should count this"
dosh notify toggle           # open the centre
dosh status                  # what everything thinks it is doing
```

If the phone has no Nerd Font, dosh fetches one for itself the first time it opens — the
glyphs alone (3 MB, from a pinned Nerd Fonts release, verified by checksum), installed into
your *user* fonts with no root and no package manager. `dosh fonts` says what is there, and
`DOSH_FONTS=0` says don't.

## On the phone

Tested against a Pixel 8 (`husky`) running postmarketOS + Hyprland. The pieces
you need, as Alpine packages (names differ on other distros — `dosh doctor`
tells you what actually matters):

| Need | Alpine package | Why |
| --- | --- | --- |
| the bar | `waybar` | the top bar, and the pill |
| toolkit | `python3`, `py3-gobject3`, `gtk4.0` | everything dosh draws |
| proper surfaces | `gtk4-layer-shell` | the centre and homescreen become real layer surfaces |
| terminal | `ptyxis` | what the Terminal tile launches (`DOSH_TERMINAL`) |
| keyboard | `squeekboard` | the Keyboard tile toggles its `sm.puri.OSK0` interface |
| radios | `networkmanager`, `bluez` | the Wi-Fi and Bluetooth tiles |
| locking | `elogind` (or `systemd`) | `loginctl lock-session` |
| glyphs | a Nerd Font | the pill's bell and the battery's icons — `dosh fonts install` fetches one, or set `DOSH_BAR_ASCII=1` for words |
| window pictures | `grim` | what the switcher's cards show; without it they are titles |

Install, run, and put dosh in your compositor config:

```sh
dosh install --systemd
dosh doctor
cat ~/.config/dosh/compositor/hyprland.conf >> ~/.config/hypr/hyprland.conf
```

`hyprland.conf` only touches dosh's own windows and keybinds. The *look* — rounded
corners, frosted blur, spring animations, the workspace slide — is a second, opt-in
snippet, because it sets global session values and would override yours:

```sh
cat ~/.config/dosh/compositor/hyprland-look.conf >> ~/.config/hypr/hyprland.conf
```

`gtk4-layer-shell` changes how dosh draws: with it, the centre is an overlay
sheet anchored to the top, and the homescreen, the settings panel and the app
drawer are full-screen layer surfaces the compositor keeps above your windows.
Without it, they are ordinary windows and the rules in `data/compositor` place
them the way the layers would. The app ids are `io.dosh.Homescreen`,
`io.dosh.Panel`, `io.dosh.Settings`, `io.dosh.Apps`, `io.dosh.Switch`,
`io.dosh.Lock`, `io.dosh.Power` and `io.dosh.Handle`; `dosh doctor` says which mode
you are in.

If another notification server is already running (phosh's, mako, dunst,
swaync), dosh will refuse the name and tell you who has it:

```
dosh: org.freedesktop.Notifications is already owned by mako (pid 4135);
      use `dosh notifyd --replace` to take over
```

Stop the other one, or run `dosh notifyd --replace` (which works when the other
server is willing to be replaced — dosh always is).

## What is on the phone

| Where | Tap | Command |
| --- | --- | --- |
| bar, right | the bell pill | `dosh notify toggle` |
| bar, right | right-click the pill | `dosh notify clear` |
| bar, right | the home glyph | `dosh home` |
| bar, right | the keyboard glyph | `dosh osk toggle` |
| homescreen | Terminal | `dosh terminal` (ptyxis) |
| homescreen | Notifications | `dosh notify toggle` |
| homescreen | Traffic | `dosh settings open` (the counters, and the way to the panel) |
| homescreen | Wi-Fi / Bluetooth | `dosh wifi toggle` / `dosh bluetooth toggle` |
| homescreen | Apps | `dosh apps open` |
| homescreen | the gear, top right | `dosh settings open` |
| drawer | an icon | `dosh apps launch <id>` |
| drawer | the ✕ | `dosh home` |
| settings | a network / a device | joins it / pairs it |
| settings | a slider / a row / a switch | volume, brightness, the screen timeout, the scheme, motion |
| anywhere | swipe up on the bottom bar, or tap it | `dosh home` |
| anywhere | swipe up and **hold**, or keep going | `dosh switch` (recents) |
| anywhere | flick **sideways** along the bar | `dosh switch last` (back to the last window) |
| anywhere | swipe **in** from either side edge | `dosh back` (leave the top surface, else Escape) |
| centre | drag the header down | closes the sheet (a short one springs back) |
| switcher | a card | raises that window |
| switcher | a card's ✕ | closes that window |
| — | **the power button**, tap | locks the session (via the port's power-key watcher; see below) |
| — | **the power button**, hold | `dosh power` |

A phone has no keyboard, but a USB or Bluetooth one is a rescue shell when the
on-screen keyboard is the thing that broke, so the compositor snippets also bind:

| Key | Command | Key | Command |
| --- | --- | --- | --- |
| `Super+Return` | `dosh terminal` | `Super+N` | `dosh notify toggle` |
| `Super+L` | `dosh lock` | `Super+Space` | `dosh home` |
| `Super+K` | `dosh osk toggle` | `Super+W` / `Super+B` | `dosh wifi toggle` / `dosh bluetooth toggle` |
| `Super+Tab` | `dosh switch` | `Super+Backspace` | `dosh back` |

## Command line

```sh
dosh notifyd [--replace] [--timeout MS] [--verbose]   # the notification server
dosh notify {list,count,watch,toggle,clear,add,pin,unpin,dismiss}
dosh bar [-- waybar args]                            # waybar with the dosh config
dosh home                                            # show the homescreen
dosh apps [list] [--json]                            # what is installed (the drawer's data)
dosh apps open                                       # the app drawer
dosh apps launch ID                                  # start one, by id or by name
dosh fonts [status|install]                          # the Nerd Font, and installing it
dosh settings [open]                                 # Wi-Fi, Bluetooth, sound, screen
dosh switch [open|last]                              # the switcher, or back to the last window
dosh back                                            # the back gesture
dosh windows [--json]                                # what is open (the switcher's data)
dosh handle                                          # the gesture edges: home, recents, back
dosh session [--no-bar] [--no-homescreen] [--no-handle] [--no-daemon]
dosh terminal [-- command]                           # ptyxis
dosh {wifi,bluetooth,osk} {on,off,toggle,status}     # radios and keyboard
dosh lock                                            # the curtain: swipe up to open
dosh battery [status|watch]                          # the readout, and the bar's animation
dosh power                                           # reboot / power off / bootloader
dosh status [--json]                                 # what everything is doing
dosh doctor [--json]                                 # dependencies, honestly
dosh install [--force] [--systemd] [--enable] [--dbus-service]
dosh paths
```

Everything takes `--state FILE` where a store is involved, which is how the test
suite keeps itself hermetic.

## Environment

dosh's behaviour is the environment, the palette, and two small settings files it owns:
`screen.json` (the timeout the port's daemon reads) and `appearance.json` (the scheme and
the motion switch). Every path has an override, which is also how it is tested, and every
control that reaches outside dosh (a radio, a slider, the port's idle daemon) has one too,
so a surface can be pointed somewhere harmless.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOSH_COMMAND` | `dosh` from `$PATH`, else `python3 -m dosh` | how children re-enter dosh; parsed like a shell word, so quote a path with spaces |
| `DOSH_TERMINAL` | `ptyxis` | what the Terminal tile launches (may carry arguments) |
| `DOSH_OSK_COMMAND` | — | run this instead of squeekboard when it is not on the bus |
| `DOSH_OSK_WITH_TERMINAL` | `0` | `1` raises the on-screen keyboard whenever the Terminal tile launches it |
| `DOSH_OSK_HOOK` | — | a command to run after the keyboard is shown or hidden (a session script, not dosh's) |
| `DOSH_LOCK_COMMAND` | — | run this instead of dosh's own lock screen (`swaylock -f`, `gtklock`, …) |
| `DOSH_BOOTLOADER_COMMAND` | `pu-bootloader` | what the power modal's Bootloader square runs |
| `DOSH_APPS_DIRS` | the XDG data dirs | colon-separated data directories to read `.desktop` files from (the drawer) |
| `DOSH_NET_DIR` | `/sys/class/net` | where the traffic counters are read from |
| `DOSH_BACKLIGHT_DIR` | `/sys/class/backlight` | where the backlight device lives |
| `DOSH_POWER_SUPPLY_DIR` | `/sys/class/power_supply` | where the battery is read from |
| `DOSH_BAR_ASCII` | `0` | `1` avoids Nerd Font glyphs: words in the bar, drawn cells for the battery |
| `DOSH_BAR_PLAIN` | `0` | `1` forces the plain `[###--]` battery, whatever the fonts are |
| `DOSH_FONTS` | — | `0` stops dosh installing a Nerd Font for itself when one is missing |
| `DOSH_PREVIEWS` | — | `0` stops the switcher photographing the screen at all |
| `DOSH_PREVIEW_COMMAND` | `grim -g {geometry} -s 1 -t png {target}` | how a preview is taken; `{geometry}` is `"x,y wxh"` and needs quoting in a template |
| `DOSH_CONFIG_DIR` | `~/.config/dosh` | installed data, user overrides, and `screen.json` |
| `DOSH_STATE_DIR` | `~/.local/state/dosh` | the notification store |
| `DOSH_DATA_DIR` | the installed tree, else the checkout | where stylesheets and configs are read from |
| `DOSH_DEBUG` | — | re-raise an exception from `dosh` instead of printing one line |
| `DOSH_PYTHON` | `python3` | interpreter for `bin/dosh` |

## Design

Classic Ubuntu, kept honest. `dosh/palette.py` is the only place a colour may
live: GTK gets `@define-color` injected at load time, and the waybar stylesheet —
which cannot use variables — is checked against the palette by
`tests/test_palette.py`, which fails if it grows a colour the palette does not
have.

| Name | Value | Where |
| --- | --- | --- |
| aubergine | `#772953` | the pill, the hero tile, anything alive |
| aubergine deep | `#2c001e` | the bar, and the full-screen surfaces' ground |
| aubergine glass | `rgba(44, 0, 30, 0.92)` | the centre's sheet and the power card: frosted on purpose, so the compositor's blur has something to show through |
| aubergine mid | `#4a1136` | cards and tiles |
| plum | `#8d4c78` | hairlines, focus |
| orange | `#e95420` | the badge, the live state, urgency |
| fg / dim / faint | `#f6eef3` `#c2a3b6` `#8d7183` | text, in three weights of attention |

Two rules keep the surfaces consistent: type comes in a small number of sizes
(the pill, cards, the clock), and nothing has a border unless it is interactive
(`plum`) or urgent (`orange`).

`dosh/tokens.py` is the same idea for *shape and motion*: the radii, the type scale
and the animation durations, so a hover, a card and a page transition all move at the
same speed. `tests/test_tokens.py` holds the stylesheet to that table the way
`tests/test_palette.py` holds it to the palette, and `dosh/anim.py` is the one tween
every surface animates with — on GTK's frame clock, so frames land on vsync.

`dosh/palette.py` holds the colours for **both schemes**, and the light table has
exactly the same keys as the dark one — so a scheme is a table change, not a stylesheet
change, and `dosh/appearance.py` is where the choice lives.

`docs/ARCHITECTURE.md` explains how the surfaces fit together, why the
JSON store is the source of truth rather than any one process, and what adding
toasts would take.

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

479 tests. No display, no compositor and no session bus required — but **PyGObject
(`gi`)** is: the modules that draw GTK import it at the top, so a host without it
cannot even *load* those test modules. The plain-Python half — the store, the
parsers, the desktop-entry catalogue, the traffic counters, the screen-timeout file —
runs anywhere: `python3 -m unittest tests.test_store tests.test_network
tests.test_traffic tests.test_apps tests.test_focus tests.test_bluetooth
tests.test_device tests.test_palette tests.test_screen`. The one test that needs a
bus (`tests/test_daemon.py`) starts its own with `dbus-run-session`, and skips
itself when that, `notify-send` or `gi` is missing.

The suite is written to catch the things that actually broke while building
this: a `shlex.quote` that quoted a whole command instead of each argument, a
homescreen whose natural width was 616px on a 412dp screen, a layer surface
whose window refused to be resized by the compositor (an 824px column in the
corner of a 1080px panel), a swipe that opened the phone on a forty-pixel
twitch, a daemon that could not be replaced, a bare `dosh notify` with no
`--json`, a store that kept contentless rows, expiry that only worked when a
daemon happened to be running, and a saved Wi-Fi profile that silently kept the
wrong password (nmcli refuses the update `device wifi connect … password` asks
for).

## What is deliberately missing

In rough order of how likely it is to be missed:

* **Cellular.** A `Wwan` class shaped like `Wifi`
  (`org.freedesktop.NetworkManager`'s `WwanEnabled`) would give the Pixel 8's
  modem a tile. The radios dosh has are Wi-Fi and Bluetooth; the modem is the one
  it does not, and it is the gap a phone notices first.
* **Toasts.** The pill badge is the indicator; nothing pops up. Adding them means
  a layer-shell surface anchored top that shows the newest notification for its
  expiry and hides itself — one more GTK window and one more timeout, on purpose
  not in v1. `docs/ARCHITECTURE.md` already has the shape.
* **A real lock.** `dosh lock` raises dosh's own curtain (a swipe opens the
  phone); it is not a security boundary and does not ask for a password. Point
  `DOSH_LOCK_COMMAND` at `swaylock -f`, `gtklock` or your locker of choice for a
  session lock that actually keeps people out.
* **Screen rotation.** The compositor's business, and a terminal does not care.

Volume and brightness used to head this list. They are on the Settings panel now
(`dosh/device.py`), which is where a control that is not a tile belongs.

App switching used to be here too, and it was the loudest omission: a phone with no
keyboard had no way to move between its windows at all. It is `dosh switch` now — a grid
of what is open, raised by swiping up on the handle and keeping going — because "that is
the compositor's business" is not an answer you can give a thumb. Its cards carry pictures
of the windows, with one honest limit: a client can only photograph the *screen*, so a
window on another workspace cannot be pictured and falls back to its title.

## Layout

```
bin/dosh                 run dosh from a checkout
dosh/                    the package
  palette.py             the only place a colour lives
  fonts.py               what a font can actually draw, asked of fontconfig
  tokens.py              the shape and motion vocabulary: radii, type, durations
  appearance.py          the scheme and the motion switch, as a file
  anim.py                tweens on the GTK frame clock, and the easing curves
  stream.py              streaming JSON into waybar: the pill and the battery
  store.py               the notification store (stdlib only, flock-guarded)
  notifyd.py             the org.freedesktop.Notifications server
  panel.py               the notification centre
  homescreen.py          clock, terminal, switches, traffic, and the drawer's tile
  appdrawer.py           the app drawer: a grid of everything installed
  switcher.py            the switcher: a grid of the windows already open
  previews.py            the window pictures the switcher shows (stdlib only)
  apps.py                desktop-entry discovery and launching (stdlib only)
  settings.py            the settings panel: network, bluetooth, sound, screen
  network.py             Wi-Fi by nmcli (stdlib only)
  bluetooth.py           BlueZ by bluetoothctl (stdlib only)
  device.py              volume (wpctl) and brightness (sysfs) (stdlib only)
  screen.py              the screen-timeout file the port's daemon reads (stdlib only)
  power.py               the power modal: reboot, power off, bootloader
  traffic.py             network counters from sysfs (stdlib only)
  focus.py               finding an open window, by hyprctl (stdlib only)
  lockscreen.py          the curtain: clock, date, swipe up to open
  handle.py              the gesture edges: the bottom bar and the two back edges
  gestures.py            the phone's gestures, as arithmetic (stdlib only)
  bar.py                 the pill's data, and waybar config rendering
  battery.py             the battery: a readout the bar animates (stdlib only)
  backends.py            Wi-Fi, Bluetooth, squeekboard, lock, terminal
  ipc.py                 io.dosh.Shell, and the store watcher
  theme.py               stylesheet injection, icons, layer shell
  cli.py                 the command line
data/                    waybar config + style, GTK css, units, compositor snippets
tests/                   the test suite
docs/                    ARCHITECTURE.md, and this repo's audit + refinement plan
```
