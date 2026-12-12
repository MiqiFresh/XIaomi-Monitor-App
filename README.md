<p align="center">
  <img src="icon.png" width="128" alt="Monitor Control logo">
</p>

<h1 align="center">Xiaomi Monitor App</h1>

<p align="center">
  Control your Xiaomi G34WQi monitor from Windows: no more digging through the joystick menu.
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
- **Profiles**: save every setting plus HDR and refresh rate, restore them in one click
- **OSD language and menu lock**
- **Setting Lab**: scans all 256 DDC/CI codes and lets you test and name unknown ones
  (every test undoes itself after 10 seconds unless you keep it)
- Runs locally only (nothing leaves your PC), standard library only, no installs beyond Python

## Requirements

- Windows 10 or 11
- [Python 3](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"** when installing). No extra packages needed.
- **DDC/CI** switched on in the monitor (it is on by default on the G34WQi)
- Monitor connected straight to the graphics card with HDMI or DisplayPort
  (some docks and adapters block DDC/CI)
- Microsoft Edge (already on every Windows PC) for the app window

## Install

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

## Command line

`monitor_control.py` also works on its own:

```
python monitor_control.py --list            list monitors and supported settings
python monitor_control.py --get 10          read a setting (code in hex, 10 = brightness)
python monitor_control.py --set 10 40       write a setting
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
| HDR and refresh rate (through Windows) | FreeSync, refresh-rate overlay, Target crosshair |
| | Backstrip lighting, LED light, menu settings, split screen |

Notes:

- **RGB gain only works in the User colour preset.** The app skips gains when a profile
  uses another preset.
- Xiaomi's extra codes (0xA8, 0xB4, 0xE3, 0xED, 0xFD) accept writes but don't change
  anything, and 0xFA / 0xFF just repeat the previous reply. The app lists these under
  "Left alone" and won't write to them.
- For low blue light from the PC, Windows **Night light** (Settings → System → Display)
  does the same job in software.

## Safety

The app never writes the factory-reset codes on its own (they need a confirm click), never
touches service-mode codes, and only uses standard DDC/CI commands. It can't change the
monitor's firmware.

## Files

| File | What it is |
|---|---|
| `Open Monitor Control.bat` | Launcher |
| `app.py` | Local server (127.0.0.1 only) + Windows HDR / refresh-rate APIs |
| `monitor_control.py` | DDC/CI backend and command line |
| `ui.html` | The interface |
| `app.ico`, `icon.png` | App icon |

Your profiles, scan results and setting names are saved next to the app as
`profiles.json`, `scan_results.json` and `setting_names.json`.

## License

[MIT](LICENSE)
