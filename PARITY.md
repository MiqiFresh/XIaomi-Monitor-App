# Windows ↔ Ubuntu parity

Every behaviour of the finished Windows version, and how the Ubuntu version does the same.
Test machine: Ubuntu 24.04, GNOME 46 on Wayland, Intel Iris Xe (monitor on DP-1, i2c bus 14),
NVIDIA dGPU present but not driving the monitor.

Status column: **plan** = Stage 1 plan, replaced by how it was verified in Stage 3.

## Monitor knowledge (shared code, not re-tested)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 1 | G34WQi recognised by capabilities signature `G34WQI_SIG` | Same code in `app.py`; ddcutil returns the monitor's raw capabilities string, so the same substring matches | plan |
| 2 | `G34WQI_BLOCKED` codes with reasons, shown under "Left alone" | Same shared code | plan |
| 3 | `BLOCKED` codes (0xFF, 0x0E, 0x3E) | Same shared code | plan |
| 4 | `JOYSTICK_ONLY` list shown in the UI | Same shared code | plan |
| 5 | Unadvertised working codes 0x6C 0x6E 0x70 0xCA 0xC0 shown without a scan | Same shared code | plan |
| 6 | Capabilities list CC twice: parser de-duplicates options | Same shared parser | plan |
| 7 | RGB gains only in User presets (`USER_PRESETS`); profiles skip gains otherwise | Same shared `apply_profile` | plan |
| 8 | Scan retries silent codes once | Same shared `scan()` | plan |
| 9 | Scan keeps codes found in earlier scans (`scan_results.json`) | Same shared `State.scan`; key is the connector name (e.g. `DP-1`) instead of `DISPLAY1` | plan |
| 10 | Profiles only save known, unblocked settings | Same shared code | plan |
| 11 | Profiles never write blocked codes on apply | Same shared code | plan |
| 12 | Well-known values turn ranges into choices (0xCA) | Same shared code | plan |
| 13 | MCCS tables, `ACTIONS`, `READ_ONLY`, `HIDDEN`, `NO_PROFILE`, `PROFILE_FIRST` (presets first + 0.3 s settle) | Same shared code | plan |

## DDC/CI backend

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 14 | Monitor list (`list_monitors`) | `ddcutil detect`; bus number + EDID mfg/model/serial; connector from `/sys/class/drm/*/i2c-N` | plan |
| 15 | Capabilities string | `ddcutil --bus N capabilities --verbose` → raw "Unparsed capabilities string" | plan |
| 16 | `get(code)` → (current, max) | `ddcutil --bus N getvcp XX --verbose`, raw mh/ml/sh/sl bytes, same as dxva2 | plan |
| 17 | `set(code, value)` + 50 ms pause | `ddcutil --bus N setvcp XX V --noverify` (dxva2 doesn't verify either) | plan |
| 18 | Retry: 3 tries, 50/100/150 ms back-off; scan uses 1 try | Same loop around each ddcutil call | plan |
| 19 | One DDC/CI call at a time per monitor (lock) | Same lock | plan |
| 20 | `--demo` fake monitor with the real G34WQi capabilities | Shared `FakeMonitor` | plan |
| 21 | No sudo at runtime | `i2c-dev` loaded at boot, `i2c` group, udev rule (group + `uaccess`) | plan |
| 22 | NVIDIA DDC/CI fix | ddcutil's documented `NVreg_RegistryDwords=RMUseSwI2c=0x01;RMI2cSpeed=100`, applied by the installer only when the NVIDIA driver is loaded (not the case on this PC: the monitor is on the Intel GPU) | plan |

## Display (HDR, refresh rate)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 23 | Refresh-rate list for the current resolution, current Hz, resolution | GNOME: Mutter `DisplayConfig.GetCurrentState` over D-Bus (`busctl`); KDE: `kscreen-doctor -j`; X11: `xrandr` | plan |
| 24 | Switch refresh rate (persistent, like Windows `CDS_UPDATEREGISTRY`) | GNOME: `ApplyMonitorsConfig` method 2 (persistent); KDE: `kscreen-doctor output.X.mode.Y`; X11: `xrandr --rate` | plan |
| 25 | HDR on/off | GNOME 47+: Mutter `color-mode`; KDE Plasma 6: `kscreen-doctor output.X.hdr.enable`; GNOME 46 (this PC): **not possible**, reported unsupported with the reason, switch greyed out | plan |
| 26 | Bits per colour badge | No API for it on Linux desktops: badge hidden (Windows hides it too when unknown) | plan |
| 27 | Friendly monitor name | Mutter `display-name` / EDID name; G34WQi still shows "Xiaomi G34WQi" | plan |
| 28 | Profiles store and restore HDR + Hz | Same shared code; HDR is skipped silently where unsupported, as on Windows | plan |

## Server (shared)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 29 | 127.0.0.1 only, port 47821 | Same | plan |
| 30 | Origin check on POST | Same | plan |
| 31 | Validates monitor index | Same | plan |
| 32 | Always replies with an error message instead of dropping the connection | Same | plan |
| 33 | Routes: state, set, scan, hdr, hz, name, profile save/apply/delete, ping, `/`, icon, favicon | Same | plan |
| 34 | Blocked codes refused by `/api/set` | Same | plan |
| 35 | Setting names (`setting_names.json`) | Same | plan |

## Window and lifecycle

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 36 | `--app` window, 1180×800, own profile dir, no first-run | Chrome / Chromium / Edge / Brave with the same flags; profile in `~/.local/share/MonitorControl/window` (snap Chromium: its own folder) | plan |
| 37 | Flags that stop background timer throttling | Same three flags | plan |
| 38 | Fallback to default browser | `webbrowser.open` (xdg-open) | plan |
| 39 | Auto-quit 75 s after last ping | Same shared code | plan |
| 40 | Single instance: second launch opens a window only | Same shared code (port already in use) | plan |
| 41 | Error log `error_log.txt` + dialog | Same log; dialog with `zenity`, falling back to `notify-send` | plan |
| 42 | "No monitor found" dialog | Same text via `zenity`, plus a hint when ddcutil is missing or the i2c devices aren't accessible | plan |
| 43 | `icon.png` and favicon served | Same | plan |
| 44 | UI wording that names Windows | Server sends OS wording (`text`); Windows sends none, so the page keeps its current Windows text | plan |
| 45 | `--install` / `--uninstall` shortcuts with the icon | `.desktop` entry in the app menu and on the Desktop (marked trusted), `icon.png` | plan |
| 46 | Launcher without a console (`Open Monitor Control.bat` + `pythonw`) | App-menu entry (`Terminal=false`); `install_ubuntu.sh` does the one-time setup; `python3 app.py` from a terminal | plan |
| 47 | `app.py --demo`, `--no-window` | Same | plan |

## Command line (`monitor_control.py`, shared)

| # | Item | Ubuntu | Status |
|---|---|---|---|
| 48 | `--list`, `--caps`, `--get`, `--set` (decimal or 0x hex), `--scan`, `--save-profile`, `--apply-profile`, `--demo`, `--monitor N` | Same shared code | plan |
| 49 | No arguments opens the Tk window | Same; installer adds `python3-tk` (bundled with Python on Windows) | plan |
