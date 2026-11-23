# dosh

A bare mobile shell for a phone that is really a terminal.

phosh is a GNOME session wearing a phone costume. dosh is the opposite: it owns
exactly seven things and refuses to grow.

1. **A top bar** — waybar, 56px, deep Ubuntu aubergine. Tall enough to cover the
   camera punch-hole, with the clock and the battery held clear of the panel's
   rounded corners.
2. **A pill in that bar** that opens the notification centre, where you can
   **pin** a notification (it stays, and never expires) or **dismiss** it.
3. **A notification server**, because something has to be
   `org.freedesktop.Notifications`, and it should be the thing drawing the pill.
4. **A homescreen** whose entire job is: launch ptyxis, raise the keyboard, open
   the app drawer, and show Wi-Fi and Bluetooth.
5. **An app drawer** — every application on the machine, as a grid of icons,
   discovered from the desktop entries each time it opens. It is the one thing
   dosh added after deciding it did not need a launcher: a phone whose shell is six
   tiles makes an installed program an invisible program, and the fix for that is a
   drawer, not a folder of favourites.
6. **A lock screen** — the clock, the date, and *swipe up to open*. A curtain,
   not a password box: the phone it was written on has no keyboard, and one that
   asks for a password it cannot receive is a brick with a clock on it.
   `$DOSH_LOCK_COMMAND` hands the job to a real session locker when you want one.
   Nothing on the homescreen raises it — **the power button does** (see below).
7. **A handle** in the bottom edge — a pill you can see, a swipe up and a tap,
   both of which show the homescreen. It is the one gesture that keeps a
   full-screen terminal from being a one-way door.

No window switcher, no settings app, no dock, no widgets. On a Pixel 8 running a
wlroots compositor (Hyprland, sway, labwc, dwl), that is enough to live in a
terminal with a shell that stays out of the way.

```
┌──────────────────────────────────────────────┐
│ 20:18                          ⌂  🔔 2  ▮ 76% │   waybar
├──────────────────────────────────────────────┤
│  20:18                                       │
│  Friday 20 November                          │
│  ┌────────────────────────────────────────┐  │
│  │  >_  Terminal                          │  │  ← ptyxis
│  └────────────────────────────────────────┘  │
│  [ 🔔 Notifications ]  [ ⌨ Keyboard        ]  │
│  [ 📶 Wi-Fi   On    ]  [ ᛒ Bluetooth   On  ]  │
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
| glyphs | a Nerd Font | the pill's bell; otherwise set `DOSH_BAR_ASCII=1` |

Install, run, and put dosh in your compositor config:

```sh
dosh install --systemd
dosh doctor
cat ~/.config/dosh/compositor/hyprland.conf >> ~/.config/hypr/hyprland.conf
```

`gtk4-layer-shell` changes how dosh draws: with it, the centre is an overlay
sheet anchored to the top and the homescreen is a full-screen layer surface that
the compositor keeps above your windows. Without it, both are ordinary windows,
and the rules in `data/compositor` place them the way the layers would. The app
ids are `io.dosh.Homescreen` and `io.dosh.Panel`; `dosh doctor` says which mode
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
| homescreen | Terminal | `dosh terminal` (ptyxis) |
| homescreen | Notifications | `dosh notify toggle` |
| homescreen | Keyboard | `dosh osk toggle` |
| homescreen | Wi-Fi / Bluetooth | `dosh wifi toggle` / `dosh bluetooth toggle` |
| homescreen | Apps | `dosh apps open` |
| drawer | an icon | `dosh apps launch <id>` |
| drawer | the ✕ | `dosh home` |
| anywhere | the bottom handle | `dosh home` (swipe up on the pill, or tap it) |
| — | **the power button** | locks the session (via `pu-power-key` on the port; see below) |

A phone has no keyboard, but a USB or Bluetooth one is a rescue shell when the
on-screen keyboard is the thing that broke, so the compositor snippets also bind:

| Key | Command | Key | Command |
| --- | --- | --- | --- |
| `Super+Return` | `dosh terminal` | `Super+N` | `dosh notify toggle` |
| `Super+L` | `dosh lock` | `Super+Space` | `dosh home` |
| `Super+K` | `dosh osk toggle` | `Super+W` / `Super+B` | `dosh wifi toggle` / `dosh bluetooth toggle` |

## Command line

```sh
dosh notifyd [--replace] [--timeout MS] [--verbose]   # the notification server
dosh notify {list,count,watch,toggle,clear,add,pin,unpin,dismiss}
dosh bar [-- waybar args]                            # waybar with the dosh config
dosh home                                            # show the homescreen
dosh apps [list] [--json]                            # what is installed (the drawer's data)
dosh apps open                                       # the app drawer
dosh apps launch ID                                  # start one, by id or by name
dosh handle                                          # the bottom handle (swipe up to go home)
dosh session [--no-bar] [--no-homescreen] [--no-handle] [--no-daemon]
dosh terminal [-- command]                           # ptyxis
dosh {wifi,bluetooth,osk} {on,off,toggle,status}     # radios and keyboard
dosh lock                                            # the curtain: swipe up to open
dosh status [--json]                                 # what everything is doing
dosh doctor [--json]                                 # dependencies, honestly
dosh install [--force] [--systemd] [--enable] [--dbus-service]
dosh paths
```

Everything takes `--state FILE` where a store is involved, which is how the test
suite keeps itself hermetic.

## Environment

dosh has no config file for its own behaviour — four environment variables and
the palette. Every path has an override, which is also how it is tested.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOSH_COMMAND` | `dosh` from `$PATH`, else `python3 -m dosh` | how children re-enter dosh; parsed like a shell word, so quote a path with spaces |
| `DOSH_TERMINAL` | `ptyxis` | what the Terminal tile launches (may carry arguments) |
| `DOSH_OSK_COMMAND` | — | run this instead of squeekboard when it is not on the bus |
| `DOSH_LOCK_COMMAND` | — | run this instead of dosh's own lock screen (`swaylock -f`, `gtklock`, …) |
| `DOSH_BAR_ASCII` | `0` | `1` uses words instead of Nerd Font glyphs |
| `DOSH_CONFIG_DIR` | `~/.config/dosh` | installed data and user overrides |
| `DOSH_STATE_DIR` | `~/.local/state/dosh` | the notification store |
| `DOSH_DATA_DIR` | the installed tree, else the checkout | where stylesheets and configs are read from |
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
| aubergine deep | `#2c001e` | the bar and sheet ground |
| aubergine mid | `#4a1136` | cards and tiles |
| plum | `#8d4c78` | hairlines, focus |
| orange | `#e95420` | the badge, the live state, urgency |
| fg / dim / faint | `#f6eef3` `#c2a3b6` `#8d7183` | text, in three weights of attention |

Two rules keep the surfaces consistent: type comes in a small number of sizes
(the pill, cards, the clock), and nothing has a border unless it is interactive
(`plum`) or urgent (`orange`).

`docs/ARCHITECTURE.md` explains how the surfaces fit together, why the
JSON store is the source of truth rather than any one process, and what adding
toasts would take.

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

225 tests, about thirteen seconds. No display, no compositor and no session bus
required: the one test that needs a bus (`tests/test_daemon.py`) starts its own
with `dbus-run-session`, and skips itself when that or `notify-send` is missing.

The suite is written to catch the things that actually broke while building
this: a `shlex.quote` that quoted a whole command instead of each argument, a
homescreen whose natural width was 616px on a 412dp screen, a layer surface
whose window refused to be resized by the compositor (an 824px column in the
corner of a 1080px panel), a swipe that opened the phone on a forty-pixel
twitch, a daemon that could not be replaced, a bare `dosh notify` with no
`--json`, a store that kept contentless rows, and expiry that only worked when a
daemon happened to be running.

## What is deliberately missing

In rough order of how likely it is to be missed:

* **Toasts.** The pill badge is the indicator; nothing pops up. Adding them means
  a layer-shell surface anchored top that shows the newest notification for its
  expiry and hides itself — one more GTK window and one more timeout, on purpose
  not in v1.
* **Cellular.** A `Wwan` class shaped like `Wifi`
  (`org.freedesktop.NetworkManager`'s `WwanEnabled`) would give the Pixel 8's
  modem a tile.
* **Volume and brightness.** Both are one `wpctl`/`brightnessctl` call; neither
  is on the homescreen because the terminal is where you fix that.
* **App switching.** Deliberately left to the compositor. dosh is not a WM. The
  drawer *launches*; moving between what is already running is still the
  compositor's business, and a task switcher is the feature most likely to be
  added next for exactly that reason.
* **A real lock.** `dosh lock` raises dosh's own curtain (a swipe opens the
  phone); it is not a security boundary and does not ask for a password. Point
  `DOSH_LOCK_COMMAND` at `swaylock -f`, `gtklock` or your locker of choice for a
  session lock that actually keeps people out.
* **Screen rotation.** The compositor's business, and a terminal does not care.

## Layout

```
bin/dosh                 run dosh from a checkout
dosh/                    the package
  palette.py             the only place a colour lives
  store.py               the notification store (stdlib only, flock-guarded)
  notifyd.py             the org.freedesktop.Notifications server
  panel.py               the notification centre
  homescreen.py          clock, terminal, switches, and the drawer's tile
  appdrawer.py           the app drawer: a grid of everything installed
  apps.py                desktop-entry discovery and launching (stdlib only)
  lockscreen.py          the curtain: clock, date, swipe up to open
  handle.py              the bottom pill: swipe up or tap to go home
  bar.py                 the pill's data, and waybar config rendering
  backends.py            Wi-Fi, Bluetooth, squeekboard, lock, terminal
  ipc.py                 io.dosh.Shell, and the store watcher
  theme.py               stylesheet injection, icons, layer shell
  cli.py                 the command line
data/                    waybar config + style, GTK css, units, compositor snippets
tests/                   the test suite
docs/ARCHITECTURE.md     how it fits together
```
