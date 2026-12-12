# Windows ↔ Ubuntu parity

Every behaviour of the finished Windows version, and how the Ubuntu version does the same.
Test machine: Ubuntu 24.04, GNOME 46 on Wayland, Intel Iris Xe (monitor on DP-1, i2c bus 14),
NVIDIA dGPU present but not driving the monitor.

Status: ✅ verified on the real G34WQi on Ubuntu (how is in the cell), ⚠️ differs from Windows.

**Differences from Windows:** HDR can't be switched on GNOME 46 (#25); a refresh-rate change lasts
until logout (#24); no bit-depth badge (#26). Everything else behaves the same.

## Monitor knowledge (shared code, not re-tested)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 1 | G34WQi recognised by capabilities signature `G34WQI_SIG` | Same code in `app.py`; ddcutil returns the monitor's raw capabilities string, so the same substring matches | ✅ Detected on Ubuntu: ddcutil's raw string matches; server labels it "Xiaomi G34WQi" |
| 2 | `G34WQI_BLOCKED` codes with reasons, shown under "Left alone" | Same shared code | ✅ All 11 shown under "Left alone" with reasons (server + UI checked) |
| 3 | `BLOCKED` codes (0xFF, 0x0E, 0x3E) | Same shared code | ✅ 0xFF/0x0E/0x3E refused by `/api/set` (tested on `--demo`, same code) |
| 4 | `JOYSTICK_ONLY` list shown in the UI | Same shared code | ✅ All 17 shown on Gaming & HDR page |
| 5 | Unadvertised working codes 0x6C 0x6E 0x70 0xCA 0xC0 shown without a scan | Same shared code | ✅ All five read and shown on first load, no scan |
| 6 | Capabilities list CC twice: parser de-duplicates options | Same shared parser | ✅ 0xCC has 14 options, not 28 |
| 7 | RGB gains only in User presets (`USER_PRESETS`); profiles skip gains otherwise | Same shared `apply_profile` | ✅ Shared code unchanged; gains set/read/restored in User preset |
| 8 | Scan retries silent codes once | Same shared `scan()` | ✅ Shared; with ddcutil the batch counts as the first try (retry counts unchanged) |
| 9 | Scan keeps codes found in earlier scans (`scan_results.json`) | Same shared `State.scan`; key is the connector name (e.g. `DP-1`) instead of `DISPLAY1` | ✅ `scan_results.json` written under `DP-1` |
| 10 | Profiles only save known, unblocked settings | Same shared code | ✅ Saved profile had only known, unblocked codes |
| 11 | Profiles never write blocked codes on apply | Same shared code | ✅ Shared code unchanged; apply ran with no rejected codes |
| 12 | Well-known values turn ranges into choices (0xCA) | Same shared code | ✅ 0xCA shown as OSD disabled / enabled |
| 13 | MCCS tables, `ACTIONS`, `READ_ONLY`, `HIDDEN`, `NO_PROFILE`, `PROFILE_FIRST` (presets first + 0.3 s settle) | Same shared code | ✅ Shared code unchanged |

## DDC/CI backend

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 14 | Monitor list (`list_monitors`) | `ddcutil detect`; bus number + EDID mfg/model/serial; connector from `/sys/class/drm/*/i2c-N` | ✅ `--list` finds `Mi monitor [DP-1, primary]` on bus 14; laptop panel (no DDC/CI) skipped |
| 15 | Capabilities string | `ddcutil --bus N capabilities --verbose` → raw "Unparsed capabilities string" | ✅ `--caps` prints the same string as the demo / Windows |
| 16 | `get(code)` → (current, max) | `ddcutil --bus N getvcp XX --verbose`, raw mh/ml/sh/sl bytes, same as dxva2 | ✅ Raw mh/ml/sh/sl parsed; all 40 values match a byte-level read |
| 17 | `set(code, value)` + 50 ms pause | `ddcutil --bus N setvcp XX V --noverify` (dxva2 doesn't verify either) | ✅ 10 settings set, read back, restored |
| 18 | Retry: 3 tries, 50/100/150 ms back-off; scan uses 1 try | Same loop around each ddcutil call | ✅ Same loop. **Added:** read-ahead in batches of 32 (one ddcutil call ≈ 0.34 s; scan 3 min → 52 s, Windows 15–60 s) |
| 19 | One DDC/CI call at a time per monitor (lock) | Same lock | ✅ Same lock |
| 20 | `--demo` fake monitor with the real G34WQi capabilities | Shared `FakeMonitor` | ✅ `--demo` CLI and server work |
| 21 | No sudo at runtime | `i2c-dev` loaded at boot, `i2c` group, udev rule (group + `uaccess`) | ✅ Runs as normal user without sudo (`uaccess` now; `i2c` group after next login) |
| 22 | NVIDIA DDC/CI fix | ddcutil's documented `NVreg_RegistryDwords=RMUseSwI2c=0x01;RMI2cSpeed=100`, applied by the installer only when the NVIDIA driver is loaded (not the case on this PC: the monitor is on the Intel GPU) | ✅ Installer checked: NVIDIA driver not loaded, nothing written (monitor is on the Intel GPU) |

## Display (HDR, refresh rate)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 23 | Refresh-rate list for the current resolution, current Hz, resolution | GNOME: Mutter `DisplayConfig.GetCurrentState` over D-Bus (`busctl`); KDE: `kscreen-doctor -j`; X11: `xrandr` | ✅ GNOME: 3440×1440, 180 Hz, 60/100/120/144/165/180. KDE / X11 written but untested (not this desktop) |
| 24 | Switch refresh rate (persistent, like Windows `CDS_UPDATEREGISTRY`) | GNOME: `ApplyMonitorsConfig` method 1 (temporary, see status); KDE: `kscreen-doctor output.X.mode.Y`; X11: `xrandr --rate` | ⚠️ GNOME: switches instantly, read back OK. **Differs:** kept until logout / reconnect, not saved. A saved change makes GNOME show "Keep these display settings?" and roll back after 20 s (tested). Waits 4 s after a switch: the G34WQi drops DDC/CI for ~3.7 s |
| 25 | HDR on/off | GNOME 47+: Mutter `color-mode`; KDE Plasma 6: `kscreen-doctor output.X.hdr.enable`; GNOME 46 (this PC): **not possible**, reported unsupported with the reason, switch greyed out | ⚠️ **Not possible on GNOME 46**: greyed out with "GNOME 46 has no HDR mode"; `/api/hdr` returns that message. GNOME 47+ / Plasma 6 code untested |
| 26 | Bits per colour badge | No API for it on Linux desktops: badge hidden (Windows hides it too when unknown) | ⚠️ Badge hidden: no bit-depth API on Linux desktops |
| 27 | Friendly monitor name | Mutter `display-name` / EDID name; G34WQi still shows "Xiaomi G34WQi" | ✅ Friendly name from GNOME; G34WQi label unchanged |
| 28 | Profiles store and restore HDR + Hz | Same shared code; HDR is skipped silently where unsupported, as on Windows | ✅ Profile saved at 165 Hz applied from 180 Hz: rate switched, no failed writes |

## Server (shared)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 29 | 127.0.0.1 only, port 47821 | Same | ✅ `ss` shows 127.0.0.1:47821 only |
| 30 | Origin check on POST | Same | ✅ Foreign Origin → 403 |
| 31 | Validates monitor index | Same | ✅ monitor 5 → 400 "no monitor 5" |
| 32 | Always replies with an error message instead of dropping the connection | Same | ✅ Bad JSON, missing field, unknown route, unknown profile: all answered with a message |
| 33 | Routes: state, set, scan, hdr, hz, name, profile save/apply/delete, ping, `/`, icon, favicon | Same | ✅ Every route POSTed / GET; every route and field `ui.html` uses exists on the server |
| 34 | Blocked codes refused by `/api/set` | Same | ✅ 13/13 refused with reasons (on `--demo` so a failure couldn't reach the monitor) |
| 35 | Setting names (`setting_names.json`) | Same | ✅ Name set and forgotten through `/api/name` |

## Window and lifecycle

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 36 | `--app` window, 1180×800, own profile dir, no first-run | Chrome / Chromium / Edge / Brave with the same flags; profile in `~/.local/share/MonitorControl/window` (snap Chromium: its own folder) | ✅ Launched Chrome `--app` with 1180×800 and own profile |
| 37 | Flags that stop background timer throttling | Same three flags | ✅ Same three flags on the command line |
| 38 | Fallback to default browser | `webbrowser.open` (xdg-open) | ✅ Code path (no Chromium-family browser → `webbrowser.open`) |
| 39 | Auto-quit 75 s after last ping | Same shared code | ✅ `--no-window` servers exited on their own after the last ping |
| 40 | Single instance: second launch opens a window only | Same shared code (port already in use) | ✅ Second app-menu launch: still one server, new window handed to it |
| 41 | Error log `error_log.txt` + dialog | Same log; dialog with `zenity`, falling back to `notify-send` | ✅ zenity error dialog shown; `error_log.txt` code shared |
| 42 | "No monitor found" dialog | Same text via `zenity`, plus a hint when ddcutil is missing or the i2c devices aren't accessible | ✅ Hint names the cause (ddcutil missing / no i2c access) |
| 43 | `icon.png` and favicon served | Same | ✅ `/icon.png` and `/favicon.ico` served |
| 44 | UI wording that names Windows | Server sends OS wording (`text`); Windows sends none, so the page keeps its current Windows text | ✅ Linux page says GNOME; Windows defaults kept in `ui.html` |
| 45 | `--install` / `--uninstall` shortcuts with the icon | `.desktop` entry in the app menu and on the Desktop (marked trusted), `icon.png` | ✅ `--install` → app menu + trusted Desktop entry (validated); `--uninstall` removes both; reinstall OK |
| 46 | Launcher without a console (`Open Monitor Control.bat` + `pythonw`) | App-menu entry (`Terminal=false`); `install_ubuntu.sh` does the one-time setup; `python3 app.py` from a terminal | ✅ App menu launch starts server + window (`gtk-launch`). Installer ran once (a second run needs your sudo password; every step is written to be repeatable) |
| 47 | `app.py --demo`, `--no-window` | Same | ✅ Both used in testing |

## Command line (`monitor_control.py`, shared)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 48 | `--list`, `--caps`, `--get`, `--set` (decimal or 0x hex), `--scan`, `--save-profile`, `--apply-profile`, `--demo`, `--monitor N` | Same shared code | ✅ All run on the real monitor (`--set` with decimal and 0x hex) |
| 49 | No arguments opens the Tk window | Same; installer adds `python3-tk` (bundled with Python on Windows) | ✅ Shared code unchanged; `python3-tk` present |
