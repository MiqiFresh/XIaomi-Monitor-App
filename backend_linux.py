"""
Linux backend: DDC/CI through ddcutil, HDR and refresh rate through the
desktop (GNOME's Mutter D-Bus API, KDE's kscreen-doctor, or xrandr on X11),
a Chromium-family app window and .desktop shortcuts.

Standard library only: ddcutil, busctl, kscreen-doctor and xrandr are run as
programs. install_ubuntu.sh installs ddcutil and sets up i2c access.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import webbrowser

from monitor_core import BaseMonitor, DDCError, parse_capabilities

HERE = os.path.dirname(os.path.abspath(__file__))
DDCUTIL = shutil.which("ddcutil")


# --------------------------------------------------------------------------
# DDC/CI through ddcutil
# --------------------------------------------------------------------------

def _run(cmd, timeout=20):
    """Run a program, return (exit code, stdout + stderr). Never raises for a bad exit."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


# raw reply bytes, as ddcutil --verbose prints them: mh=0x00, ml=0x64, sh=0x00, sl=0x32
_RAW = re.compile(r"mh=0x([0-9a-f]{2}),\s*ml=0x([0-9a-f]{2}),\s*sh=0x([0-9a-f]{2}),\s*sl=0x([0-9a-f]{2})", re.I)
_CONT = re.compile(r"current value\s*=\s*(\d+),\s*max value\s*=\s*(\d+)", re.I)


def parse_getvcp(out):
    """(current, max) from ddcutil getvcp --verbose output, like dxva2 returns them."""
    m = _RAW.search(out)
    if m:
        mh, ml, sh, sl = (int(x, 16) for x in m.groups())
        return (sh << 8) | sl, (mh << 8) | ml
    m = _CONT.search(out)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def connector_for_bus(bus):
    """DRM connector driving /dev/i2c-<bus>, named the way the desktop names it (DP-1, HDMI-1)."""
    for d in sorted(glob.glob("/sys/class/drm/card*-*")):
        ddc = os.path.join(d, "ddc")
        if os.path.isdir(os.path.join(d, f"i2c-{bus}")) or \
                (os.path.exists(ddc) and os.path.basename(os.path.realpath(ddc)) == f"i2c-{bus}"):
            name = re.sub(r"^card\d+-", "", os.path.basename(d))
            return name.replace("HDMI-A-", "HDMI-")
    return f"i2c-{bus}"


class Monitor(BaseMonitor):
    """One physical monitor reachable over DDC/CI. handle = i2c bus number."""

    BATCH = 32   # codes per ddcutil call (it refuses much more than 40)

    def __init__(self, bus, description, display, primary, edid=None):
        super().__init__(bus, description, display, primary)
        self.edid = edid or (None, None, None)   # (mfg, model, serial)
        self._plan, self._pre = [], {}

    def plan(self, codes):
        """Read the listed codes in batches as get() reaches them: one ddcutil call per code
        costs ~0.34 s, in a batch ~0.12 s. A batch counts as the first try for each code."""
        with self.lock:
            self._plan, self._pre = list(codes), {}

    def _batch(self, code):
        i = self._plan.index(code)
        chunk = [c for c in self._plan[i:i + self.BATCH] if c not in self._pre]
        _, out = self._ddc("getvcp", *(f"0x{c:02X}" for c in chunk), "--verbose")
        got = {}
        for part in re.split(r"(?=Getting data for )", out):
            m = re.search(r"VCP code 0x([0-9a-f]{2})", part, re.I)
            if m:
                got[int(m.group(1), 16)] = parse_getvcp(part)
        for c in chunk:
            self._pre[c] = got.get(c)

    def _ddc(self, *args):
        return _run([DDCUTIL, "--bus", str(self.handle), *args])

    def _call(self, fn, retries=3):
        """Same retry loop as the dxva2 backend: 3 tries, 50 / 100 / 150 ms apart."""
        for attempt in range(retries):
            with self.lock:
                res = fn()
            if res is not None:
                return res
            time.sleep(0.05 * (attempt + 1))
        return None

    def get(self, code, retries=3):
        with self.lock:
            planned = code in self._plan
            if planned:
                if code not in self._pre:
                    self._batch(code)
                self._plan.remove(code)
                res = self._pre.pop(code, None)
        if planned:
            if res is not None:
                return res
            retries -= 1   # the batch was this code's first try
            if retries <= 0:
                raise DDCError(f"no reply for 0x{code:02X}")
            time.sleep(0.05)

        def once():
            rc, out = self._ddc("getvcp", f"0x{code:02X}", "--verbose")
            return parse_getvcp(out) if rc == 0 else None
        res = self._call(once, retries=retries)
        if res is None:
            raise DDCError(f"no reply for 0x{code:02X}")
        return res

    def set(self, code, value):
        # --noverify: dxva2 doesn't read back either (the app does that itself)
        def once():
            rc, _ = self._ddc("setvcp", f"0x{code:02X}", str(int(value)), "--noverify")
            return True if rc == 0 else None
        with self.lock:
            self._plan, self._pre = [], {}   # values read ahead may be stale now
        if not self._call(once):
            raise DDCError(f"monitor rejected 0x{code:02X} = {value}")
        time.sleep(0.05)   # MCCS: give the monitor 50 ms after a write

    def capabilities(self):
        if self._caps is None:
            def once():
                rc, out = self._ddc("capabilities", "--verbose")
                m = re.search(r"Unparsed capabilities string:\s*(.*)", out)
                return m.group(1).strip() if rc == 0 and m else None
            self._caps = parse_capabilities(self._call(once) or "")
        return self._caps


def list_monitors():
    if not DDCUTIL:
        return []
    rc, out = _run([DDCUTIL, "detect", "--terse"], timeout=60)
    monitors = []
    for block in re.split(r"\n(?=\S)", out):
        if not block.startswith("Display "):      # skips "Invalid display" (no DDC/CI)
            continue
        bus = re.search(r"/dev/i2c-(\d+)", block)
        if not bus:
            continue
        mon = re.search(r"Monitor:\s*(.*)", block)
        mfg, model, serial = (None, None, None)
        if mon:
            parts = mon.group(1).strip().split(":")
            mfg, serial, model = parts[0], parts[-1], ":".join(parts[1:-1])
        bus = int(bus.group(1))
        monitors.append(Monitor(bus, model or f"i2c-{bus}", connector_for_bus(bus), False,
                                (mfg, model, serial)))
    try:   # name the connector the way the desktop does, and mark the primary display
        disp = Display()
        for m in monitors:
            m.display = disp.connector_for(m.edid, m.display)
        prim = disp.primary()
        for m in monitors:
            m.primary = m.display == prim
    except Exception:
        pass
    if monitors and not any(m.primary for m in monitors):
        monitors[0].primary = True
    return monitors


# --------------------------------------------------------------------------
# Display: refresh rate and HDR through the desktop
# --------------------------------------------------------------------------

def desktop_name():
    cur = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "GNOME" in cur or "UNITY" in cur:
        return "GNOME"
    if "KDE" in cur:
        return "KDE Plasma"
    if os.environ.get("XDG_SESSION_TYPE") == "x11" or (os.environ.get("DISPLAY") and
                                                       not os.environ.get("WAYLAND_DISPLAY")):
        return "X11"
    return "Linux"


def _gnome_version():
    rc, out = _run(["gnome-shell", "--version"], timeout=5)
    m = re.search(r"(\d+)(\.\d+)?", out) if rc == 0 else None
    return m.group(1) if m else ""


class GnomeDisplay:
    """Mutter's org.gnome.Mutter.DisplayConfig D-Bus API (GNOME on Wayland or X11), via busctl."""

    DEST = ["org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig"]

    def __init__(self):
        self.state()   # raises if Mutter isn't there

    def state(self):
        rc, out = _run(["busctl", "--user", "--json=short", "call", *self.DEST, "GetCurrentState"], 10)
        if rc != 0:
            raise RuntimeError("GNOME display settings aren't reachable: " + out.strip()[:200])
        serial, monitors, logical, props = json.loads(out)["data"]
        return serial, monitors, logical, props

    @staticmethod
    def _v(props, key, default=None):
        v = props.get(key)
        return v["data"] if isinstance(v, dict) and "data" in v else default

    def _monitor(self, monitors, display):
        for mon in monitors:
            if mon[0][0] == display:
                return mon
        return None

    def connector_for(self, edid, fallback):
        _, monitors, _, _ = self.state()
        for mon in monitors:
            conn, vendor, product, serial = mon[0]
            if (vendor, product, serial) == tuple(edid):
                return conn
        return fallback

    def primary(self):
        _, _, logical, _ = self.state()
        for lm in logical:
            if lm[4] and lm[5]:
                return lm[5][0][0]
        return None

    @staticmethod
    def _current(mon):
        for mode in mon[1]:
            if GnomeDisplay._v(mode[6], "is-current"):
                return mode
        return None

    def info(self, display):
        out = {"friendly": None, "hdrSupported": False, "hdrOn": False, "bpc": None,
               "hz": None, "rates": [], "width": None, "height": None}
        _, monitors, _, _ = self.state()
        mon = self._monitor(monitors, display)
        if mon is None:
            out["hdrReason"] = "GNOME doesn't list this display"
            return out
        props = mon[2]
        out["friendly"] = self._v(props, "display-name")
        cur = self._current(mon)
        if cur:
            out.update(hz=round(cur[3]), width=cur[1], height=cur[2])
            out["rates"] = sorted({round(m[3]) for m in mon[1] if m[1] == cur[1] and m[2] == cur[2]})
        modes = self._v(props, "supported-color-modes")
        if modes is None:
            out["hdrReason"] = (f"GNOME {_gnome_version()} has no HDR mode. "
                                "Newer GNOME releases add one.").replace("GNOME  ", "GNOME ")
        elif 1 not in modes:   # 1 = BT.2100 (HDR)
            out["hdrReason"] = "GNOME says this display/cable can't do HDR"
        else:
            out["hdrSupported"] = True
            out["hdrOn"] = self._v(props, "color-mode") == 1
        return out

    def _apply(self, display, mode_id=None, color_mode=None):
        """Re-apply the current layout with one monitor's mode / colour mode changed.

        Method 1 (temporary): applied at once, no dialog, kept until you log out or the
        monitor is reconnected. Method 2 (persistent) would make GNOME Shell show its own
        "Keep these display settings?" dialog and roll the change back after 20 s unless
        someone clicks Keep (tested), which Windows' API never does."""
        serial, monitors, logical, _ = self.state()
        args = [str(serial), "1", str(len(logical))]
        sig = "uua(iiduba(ssa{sv}))a{sv}"
        for x, y, scale, transform, primary, mons, _p in logical:
            args += [str(x), str(y), repr(float(scale)), str(transform),
                     "true" if primary else "false", str(len(mons))]
            for conn, *_ in mons:
                mon = self._monitor(monitors, conn)
                cur = self._current(mon)
                mid = mode_id if conn == display and mode_id else cur[0]
                if conn == display and mode_id:
                    new = next(m for m in mon[1] if m[0] == mode_id)
                    if not any(abs(s - scale) < 1e-6 for s in new[5]):
                        raise RuntimeError(f"scale {scale} isn't allowed at {mode_id}")
                cprops = []
                cm = color_mode if conn == display and color_mode is not None else \
                    self._v(mon[2], "color-mode")
                if cm is not None and self._v(mon[2], "supported-color-modes") is not None:
                    cprops = ["color-mode", "u", str(cm)]
                args += [conn, mid, str(len(cprops) // 3), *cprops]
        args += ["0"]
        rc, out = _run(["busctl", "--user", "call", *self.DEST, "ApplyMonitorsConfig", sig, *args], 15)
        if rc != 0:
            raise RuntimeError("GNOME refused the change: " + out.strip()[:200])
        # the monitor re-syncs after a mode change: on the G34WQi DDC/CI drops out twice,
        # until ~3.7 s after the switch (measured). Wait so profile writes that follow land.
        time.sleep(4.0)

    def set_hz(self, display, hz):
        _, monitors, _, _ = self.state()
        mon = self._monitor(monitors, display)
        if mon is None:
            raise RuntimeError("display not found")
        cur = self._current(mon)
        cands = [m for m in mon[1] if m[1] == cur[1] and m[2] == cur[2] and round(m[3]) == int(hz)]
        if not cands:
            raise RuntimeError(f"GNOME refused {hz} Hz (no such mode)")
        best = min(cands, key=lambda m: (abs(m[3] - int(hz)), not self._v(m[6], "is-preferred")))
        if best[0] != cur[0]:
            self._apply(display, mode_id=best[0])

    def set_hdr(self, display, on):
        if not self.info(display)["hdrSupported"]:
            raise RuntimeError(self.info(display).get("hdrReason") or "HDR isn't available")
        self._apply(display, color_mode=1 if on else 0)


class KdeDisplay:
    """KDE Plasma (Wayland) through kscreen-doctor."""

    def __init__(self):
        if not shutil.which("kscreen-doctor"):
            raise RuntimeError("kscreen-doctor missing")
        self._outputs()

    def _outputs(self):
        rc, out = _run(["kscreen-doctor", "-j"], 10)
        if rc != 0:
            raise RuntimeError("kscreen-doctor failed: " + out.strip()[:200])
        return json.loads(out[out.index("{"):])["outputs"]

    def _out(self, display):
        return next((o for o in self._outputs() if o.get("name") == display), None)

    def connector_for(self, edid, fallback):
        return fallback

    def primary(self):
        outs = [o for o in self._outputs() if o.get("enabled")]
        prim = [o for o in outs if o.get("priority") == 1 or o.get("primary")]
        return (prim or outs or [{}])[0].get("name")

    def info(self, display):
        out = {"friendly": None, "hdrSupported": False, "hdrOn": False, "bpc": None,
               "hz": None, "rates": [], "width": None, "height": None}
        o = self._out(display)
        if not o:
            out["hdrReason"] = "KDE doesn't list this display"
            return out
        modes = {str(m["id"]): m for m in o.get("modes", [])}
        cur = modes.get(str(o.get("currentModeId")))
        if cur:
            w, h = cur["size"]["width"], cur["size"]["height"]
            out.update(hz=round(cur["refreshRate"]), width=w, height=h)
            out["rates"] = sorted({round(m["refreshRate"]) for m in modes.values()
                                   if m["size"]["width"] == w and m["size"]["height"] == h})
        if "hdr" in o:   # Plasma 6 lists "hdr" for each output
            out["hdrSupported"], out["hdrOn"] = True, bool(o.get("hdr"))
        else:
            out["hdrReason"] = "This KDE Plasma version has no HDR switch (Plasma 6 adds one)"
        return out

    def set_hz(self, display, hz):
        o = self._out(display)
        if not o:
            raise RuntimeError("display not found")
        modes = {str(m["id"]): m for m in o.get("modes", [])}
        cur = modes[str(o["currentModeId"])]
        cands = [m for m in modes.values() if m["size"] == cur["size"] and round(m["refreshRate"]) == int(hz)]
        if not cands:
            raise RuntimeError(f"KDE refused {hz} Hz (no such mode)")
        best = min(cands, key=lambda m: abs(m["refreshRate"] - int(hz)))
        rc, out = _run(["kscreen-doctor", f"output.{display}.mode.{best['id']}"], 15)
        if rc != 0:
            raise RuntimeError("KDE refused the change: " + out.strip()[:200])

    def set_hdr(self, display, on):
        rc, out = _run(["kscreen-doctor", f"output.{display}.hdr.{'enable' if on else 'disable'}"], 15)
        if rc != 0:
            raise RuntimeError("KDE refused to change HDR: " + out.strip()[:200])


class X11Display:
    """Plain X11 session: refresh rate with xrandr. X11 has no HDR."""

    def __init__(self):
        if not shutil.which("xrandr"):
            raise RuntimeError("xrandr missing")
        self._query()

    def _query(self):
        rc, out = _run(["xrandr", "--query"], 10)
        if rc != 0:
            raise RuntimeError("xrandr failed: " + out.strip()[:200])
        outputs, name = {}, None
        for line in out.splitlines():
            m = re.match(r"(\S+) (connected|disconnected)( primary)?", line)
            if m:
                name = m.group(1)
                outputs[name] = {"primary": bool(m.group(3)), "modes": []}
                continue
            m = re.match(r"\s+(\d+)x(\d+)\S*\s+(.*)", line)
            if m and name:
                rates = re.findall(r"([\d.]+)([ *+]*)", m.group(3))
                outputs[name]["modes"].append((int(m.group(1)), int(m.group(2)),
                                               [(float(r), "*" in f) for r, f in rates]))
        return outputs

    def connector_for(self, edid, fallback):
        outs = self._query()
        if fallback in outs:
            return fallback
        alt = fallback.replace("-", "")   # some drivers name it DP1 instead of DP-1
        return alt if alt in outs else fallback

    def primary(self):
        return next((n for n, o in self._query().items() if o["primary"]), None)

    def _current(self, o):
        for w, h, rates in o["modes"]:
            for r, cur in rates:
                if cur:
                    return w, h, r, rates
        return None

    def info(self, display):
        out = {"friendly": None, "hdrSupported": False, "hdrOn": False, "bpc": None,
               "hz": None, "rates": [], "width": None, "height": None,
               "hdrReason": "X11 has no HDR support"}
        o = self._query().get(display)
        cur = self._current(o) if o else None
        if cur:
            w, h, r, rates = cur
            out.update(hz=round(r), width=w, height=h,
                       rates=sorted({round(x) for mw, mh, rs in o["modes"] if (mw, mh) == (w, h)
                                     for x, _ in rs}))
        return out

    def set_hz(self, display, hz):
        o = self._query().get(display)
        cur = self._current(o) if o else None
        if not cur:
            raise RuntimeError("display not found")
        w, h = cur[0], cur[1]
        rates = [x for mw, mh, rs in o["modes"] if (mw, mh) == (w, h) for x, _ in rs if round(x) == int(hz)]
        if not rates:
            raise RuntimeError(f"xrandr has no {hz} Hz mode")
        rc, out = _run(["xrandr", "--output", display, "--mode", f"{w}x{h}",
                        "--rate", f"{min(rates, key=lambda x: abs(x - int(hz))):.2f}"], 15)
        if rc != 0:
            raise RuntimeError("xrandr refused the change: " + out.strip()[:200])

    def set_hdr(self, display, on):
        raise RuntimeError("X11 has no HDR support")


class NoDisplay:
    """No supported desktop API: DDC/CI still works, HDR / refresh rate don't."""

    def connector_for(self, edid, fallback):
        return fallback

    def primary(self):
        return None

    def info(self, display):
        return {"friendly": None, "hdrSupported": False, "hdrOn": False, "bpc": None,
                "hz": None, "rates": [], "width": None, "height": None,
                "hdrReason": "This desktop has no supported display API (GNOME, KDE or X11)"}

    def set_hz(self, display, hz):
        raise RuntimeError("Can't change the refresh rate on this desktop")

    def set_hdr(self, display, on):
        raise RuntimeError("Can't change HDR on this desktop")


def Display():
    """Pick what the running desktop supports."""
    desk = desktop_name()
    order = {"GNOME": (GnomeDisplay, X11Display), "KDE Plasma": (KdeDisplay, X11Display)}.get(
        desk, (GnomeDisplay, KdeDisplay, X11Display))
    for cls in order:
        if cls is X11Display and os.environ.get("XDG_SESSION_TYPE") == "wayland":
            continue   # xrandr on Wayland only sees XWayland's fake outputs
        try:
            return cls()
        except Exception:
            continue
    return NoDisplay()


# --------------------------------------------------------------------------
# App window, shortcuts, dialogs
# --------------------------------------------------------------------------

BROWSERS = ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
            "microsoft-edge", "microsoft-edge-stable", "brave-browser"]


def _data_dir():
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        "MonitorControl")


def open_window(url):
    for name in BROWSERS:
        exe = shutil.which(name)
        if not exe:
            continue
        real = os.path.realpath(exe)
        if real.startswith("/snap/") or "/snap/bin/" in exe:
            # snap browsers can't write to hidden folders in $HOME: use the snap's own folder
            profile = os.path.expanduser(f"~/snap/{os.path.basename(exe).split('-')[0]}/common/MonitorControl")
        else:
            profile = os.path.join(_data_dir(), "window")
        # the page pings every 3 s to keep the server alive: stop the browser throttling
        # timers when the window is minimised or hidden
        subprocess.Popen([exe, f"--app={url}", "--window-size=1180,800",
                          f"--user-data-dir={profile}", "--no-first-run",
                          "--no-default-browser-check",
                          "--disable-background-timer-throttling",
                          "--disable-renderer-backgrounding",
                          "--disable-backgrounding-occluded-windows",
                          "--class=MonitorControl"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return
    webbrowser.open(url)


def _desktop_dir():
    rc, out = _run(["xdg-user-dir", "DESKTOP"], 5)
    path = out.strip() if rc == 0 else ""
    return path if path and os.path.isdir(path) else os.path.expanduser("~/Desktop")


def shortcut_paths():
    apps = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        "applications")
    return [os.path.join(_desktop_dir(), "monitor-control.desktop"),
            os.path.join(apps, "monitor-control.desktop")]


def _exec_quote(s):
    """Quote an argument for a .desktop Exec= line (freedesktop Desktop Entry spec)."""
    return '"' + re.sub(r'([\\"`$])', r"\\\1", s) + '"'


def install_shortcuts(remove=False):
    """App-menu + Desktop entries with the app icon (no terminal window)."""
    links = shortcut_paths()
    if remove:
        for p in links:
            if os.path.exists(p):
                os.remove(p)
                print("removed", p)
        _run(["update-desktop-database", os.path.dirname(links[1])], 10)
        return
    entry = "\n".join([
        "[Desktop Entry]", "Type=Application", "Version=1.0", "Name=Monitor Control",
        "Comment=Control your monitor: brightness, colour, HDR, refresh rate",
        f"Exec={_exec_quote(sys.executable)} {_exec_quote(os.path.join(HERE, 'app.py'))}",
        f"Path={HERE}", f"Icon={os.path.join(HERE, 'icon.png')}", "Terminal=false",
        "Categories=Settings;HardwareSettings;", "Keywords=monitor;brightness;DDC;display;",
        "StartupWMClass=MonitorControl", ""])
    for p in links:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(entry)
        os.chmod(p, 0o755)
    # GNOME's desktop icons only launch entries marked as trusted
    _run(["gio", "set", links[0], "metadata::trusted", "true"], 10)
    _run(["update-desktop-database", os.path.dirname(links[1])], 10)
    for p in links:
        print(("created " if os.path.exists(p) else "FAILED  ") + p)


def _dialog(kind, text):
    print(text, file=sys.stderr)
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    if shutil.which("zenity"):
        rc, _ = _run(["zenity", f"--{kind}", "--title=Monitor Control", "--no-markup",
                      "--width=460", f"--text={text}"], timeout=3600)
        if rc in (0, 1, 5):   # OK, closed, or timed out: the dialog was shown
            return
    if shutil.which("notify-send"):
        _run(["notify-send", "-a", "Monitor Control", "-i", os.path.join(HERE, "icon.png"),
              "-u", "critical" if kind == "error" else "normal", "Monitor Control", text[:900]], 10)


def show_warning(msg):
    _dialog("warning", msg)


def show_error(err):
    _dialog("error", "Monitor Control hit an error. Details are in "
                     "error_log.txt in the app folder.\n\n" + err[-600:])


def no_monitor_hint():
    if not DDCUTIL:
        return "\n\nddcutil isn't installed: run install_ubuntu.sh in the app folder."
    buses = glob.glob("/dev/i2c-*")
    if not buses:
        return "\n\nThe i2c-dev module isn't loaded: run install_ubuntu.sh in the app folder."
    if not any(os.access(b, os.R_OK | os.W_OK) for b in buses):
        return ("\n\nNo permission to use /dev/i2c-*: run install_ubuntu.sh in the app folder, "
                "then log out and back in.")
    return ""


def ui_text():
    """Wording for ui.html where the Windows page names Windows."""
    desk = desktop_name()
    vrr = {"GNOME": "then Variable Refresh Rate in Settings → Displays (on GNOME 46 first run "
                    "<code>gsettings set org.gnome.mutter experimental-features "
                    "\"['variable-refresh-rate']\"</code>).",
           "KDE Plasma": "then Adaptive Sync in System Settings → Display Configuration."}.get(
        desk, "then variable refresh rate in your graphics driver's settings.")
    return {
        "hdrVia": f"Switched through {desk}",
        "hdrNo": f"{desk} says this display/cable can't do HDR",
        "dispErr": f"Couldn't read {desk} display info.",
        "gamingLead": f"HDR and refresh rate are set through {desk}; the rest comes from the monitor.",
        "freesync": "FreeSync itself is switched on in the monitor menu, " + vrr,
    }


def set_dpi_awareness():
    pass
