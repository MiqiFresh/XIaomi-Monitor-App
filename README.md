<p align="center">
  <img src="icon.png" width="128" alt="Monitor Control logo">
</p>

<h1 align="center">Xiaomi Monitor App</h1>

<p align="center">
  Control your Xiaomi G34WQi monitor from Windows or Ubuntu: no more digging through the joystick menu.
</p>

---

Change brightness, contrast, colour, volume, HDR and refresh rate from a clean desktop
window, and save everything as one-click profiles (Gaming, Night, Work…).

Built and tested on the **Xiaomi Curved Gaming Monitor G34WQi**, but it works with most
monitors that support DDC/CI.

> Unofficial project. Not affiliated with or endorsed by Xiaomi.

## Features

- **Brightness, contrast and volume** with big sliders
- **Colour preset** (Warm / Normal / Cool / User), red/green/blue gain and black levels
- **HDR on/off** and **refresh rate** switching (48–180 Hz on the G34WQi), done through Windows
  (on Ubuntu: refresh rate through GNOME; HDR where the desktop supports it, see [Ubuntu](#ubuntu))
- **Profiles**: save every setting plus HDR and refresh rate, restore them in one click
- **OSD language and menu lock**
- **Setting Lab**: scans all 256 DDC/CI codes and lets you test and name unknown ones
  (every test undoes itself after 10 seconds unless you keep it)
- Runs locally only (nothing leaves your PC), standard library only, no installs beyond Python
  (and `ddcutil` on Ubuntu)

## Requirements

### Windows

- Windows 10 or 11
- [Python 3](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"** when installing). No extra packages needed.
- **DDC/CI** switched on in the monitor (it is on by default on the G34WQi)
- Monitor connected straight to the graphics card with HDMI or DisplayPort
  (some docks and adapters block DDC/CI)
- Microsoft Edge (already on every Windows PC) for the app window

### Ubuntu

- Ubuntu 24.04 or newer (other distributions with `ddcutil` should work too)
- Python 3 (already installed on Ubuntu). No extra Python packages needed.
- `ddcutil` and i2c access: `install_ubuntu.sh` sets these up (needs your sudo password once)
- **DDC/CI** switched on in the monitor, and a direct HDMI / DisplayPort / USB-C connection
- Chromium, Google Chrome, Microsoft Edge or Brave for the app window (otherwise it opens in
  your default browser)
- Refresh rate: GNOME (Wayland or X11), KDE Plasma, or any X11 session

## Install

### Windows

1. Click the green **Code** button above → **Download ZIP**, and unzip it anywhere
   (or `git clone` the repo).
2. Double-click **`Open Monitor Control.bat`**.

Optional: create Desktop and Start-menu shortcuts with the app icon. Open a terminal in the
folder and run:

```
python app.py --install
```

Right-click the shortcut → **Pin to taskbar** for one-click access.
Remove the shortcuts again with `python app.py --uninstall`.

### Ubuntu

1. Get the files: `git clone https://github.com/MiqiFresh/XIaomi-Monitor-App.git`
   (or **Code** → **Download ZIP** and unzip).
2. In a terminal, in that folder, run the setup once (it asks for your sudo password):

   ```
   ./install_ubuntu.sh
   ```

   It installs `ddcutil`, loads the `i2c-dev` module at every boot, adds you to the `i2c`
   group with a udev rule so the app never needs sudo, applies ddcutil's NVIDIA fix if the
   NVIDIA driver is in use, and adds **Monitor Control** to the app menu and the Desktop.
   Running it again is safe.
3. Open **Monitor Control** from the app menu (right-click → **Pin to Dash** for one-click
   access), or run `python3 app.py`.

It works straight away. Log out and back in once so the `i2c` group membership also applies
(reboot instead if the installer wrote the NVIDIA fix).

Remove the menu and Desktop entries with `python3 app.py --uninstall`; add them back with
`python3 app.py --install`.

## Command line

`monitor_control.py` also works on its own (use `python3` on Ubuntu):

```
python monitor_control.py --list            list monitors and supported settings
python monitor_control.py --get 10          read a setting (code in hex, 10 = brightness)
python monitor_control.py --set 10 40       write a setting (value in decimal, or hex as 0x28)
python monitor_control.py --scan            probe all 256 codes
python monitor_control.py --save-profile gaming.json
python monitor_control.py --apply-profile gaming.json
python monitor_control.py --demo            try it with a fake monitor
```

Try the full app without a monitor: `python app.py --demo`

## What the G34WQi does and doesn't allow

Xiaomi only exposes part of the on-screen menu over DDC/CI. I tested every item in the
menu against every DDC/CI code.

| Works from the PC | Only on the monitor's joystick |
|---|---|
| Brightness, contrast, volume | Picture mode (Standard, Energy saver, Movie, Low blue light) |
| Colour preset, RGB gain, black levels | Game mode and FPS / RPG / MOBA |
| OSD language, menu lock | Response time, gamma, sharpness, dark scene boost, DCR |
| Input source | Colour space, hue, saturation |
| HDR and refresh rate (through Windows; on Ubuntu see below) | FreeSync, refresh-rate overlay, Target crosshair |
| | Backstrip lighting, LED light, menu settings, split screen |

Notes:

- **RGB gain only works in the User colour preset.** The app skips gains when a profile
  uses another preset.
- Xiaomi's extra codes (0xA8, 0xB4, 0xE3, 0xED, 0xFD) accept writes but don't change
  anything, and 0xFA / 0xFF just repeat the previous reply. The app lists these under
  "Left alone" and won't write to them.
- For low blue light from the PC, Windows **Night light** (Settings → System → Display)
  does the same job in software. On Ubuntu use **GNOME Night Light** (Settings → Displays →
  Night Light).

## Ubuntu

The same window, profiles, Setting Lab and G34WQi knowledge as on Windows. DDC/CI goes through
`ddcutil`; HDR and refresh rate go through the desktop:

| | Windows | Ubuntu 24.04 (GNOME 46) |
|---|---|---|
| Monitor settings (DDC/CI) | Yes | Yes, same settings and limits |
| Refresh rate | Yes, saved | Yes, until you log out or reconnect the monitor |
| HDR | Yes | No: GNOME 46 has no HDR mode, so the switch is greyed out with the reason |
| Bit-depth badge | Yes | Not shown (Linux desktops don't report it) |

- **Refresh rate** changes apply instantly. GNOME would only save them permanently after its own
  "Keep these display settings?" dialog, which rolls back after 20 seconds, so the app applies
  them for the session instead. Profiles set the rate again when you apply them. For a
  permanent default, pick it once in Settings → Displays.
- The screen goes black for a second or two when the refresh rate changes, while the monitor
  re-syncs; the app waits for it before writing other settings.
- **HDR** works where the desktop offers it: newer GNOME releases and KDE Plasma 6. Only GNOME 46
  was tested.
- **FreeSync**: switch it on in the monitor menu, then Variable Refresh Rate in Settings →
  Displays (on GNOME 46 first run
  `gsettings set org.gnome.mutter experimental-features "['variable-refresh-rate']"`).
- A scan takes about 50 seconds (ddcutil is slower than Windows' DDC/CI API).
- [`PARITY.md`](PARITY.md) lists every Windows behaviour and how it was checked on Ubuntu.

## Safety

The app never writes the factory-reset codes on its own (they need a confirm click), never
touches service-mode codes, and only uses standard DDC/CI commands. It can't change the
monitor's firmware.

## Files

| File | What it is |
|---|---|
| `Open Monitor Control.bat` | Windows launcher |
| `install_ubuntu.sh` | Ubuntu setup (ddcutil, i2c access, app-menu entry) |
| `app.py` | Local server (127.0.0.1 only) and the G34WQi knowledge |
| `monitor_control.py` | Command line and the simple Tk window |
| `monitor_core.py` | Shared DDC/CI logic: settings tables, capabilities, scan, profiles |
| `backend_windows.py` | Windows: dxva2 DDC/CI, HDR / refresh-rate APIs, Edge window, shortcuts |
| `backend_linux.py` | Linux: ddcutil, GNOME / KDE / X11 display control, browser window, menu entries |
| `PARITY.md` | Windows ↔ Ubuntu behaviour checklist |
| `ui.html` | The interface |
| `app.ico`, `icon.png` | App icon |

Your profiles, scan results and setting names are saved next to the app as
`profiles.json`, `scan_results.json` and `setting_names.json`.

## License

[MIT](LICENSE)
