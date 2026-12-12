"""
Monitor Control - app window.

Runs a small local server (only reachable from this PC) and opens the
interface in a Microsoft Edge app window. Uses monitor_control.py for the
DDC/CI talking, plus Windows' own display APIs for HDR and refresh rate.

    pythonw app.py          normal start (the .bat does this)
    python app.py --demo    fake monitor, for trying the interface
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import monitor_control as mc  # noqa: E402

PORT = 47821
NAMES_FILE = os.path.join(HERE, "setting_names.json")
PROFILES_FILE = os.path.join(HERE, "profiles.json")
SCAN_FILE = os.path.join(HERE, "scan_results.json")
DDC_LOCK = threading.Lock()
DEMO = "--demo" in sys.argv

# Codes that the lab won't let you poke, with the reason shown in the UI.
BLOCKED = {
    0xFF: "Often a factory/service-mode switch on MStar monitors. Left alone on purpose.",
    0x0E: "Analog VGA clock. Does nothing on HDMI or DisplayPort.",
    0x3E: "Analog VGA clock phase. Does nothing on HDMI or DisplayPort.",
}

# Xiaomi G34WQi: what testing on the real monitor showed (Dec 2026). Recognised by its
# capabilities string. These answer when read but can't usefully be written.
G34WQI_SIG = "MStarcmds(01 02 03 07 0C E3 F3)vcp(02 04 05 08 10 12 14(04 05 08 0B)"
G34WQI_BLOCKED = {
    0x0C: "Moves together with the monitor's DCR status, but writing it doesn't switch DCR "
          "(tested). Left alone.",
    0xDC: "Reports DCR status. Picture mode can't be switched over DDC/CI on this monitor: "
          "writes are ignored (tested).",
    0x20: "Image position only applies to analog VGA. Writes are ignored (tested).",
    0x30: "Image position only applies to analog VGA. Writes are ignored (tested).",
    0xA8: "Xiaomi code. Accepts writes but nothing changes (tested).",
    0xB4: "Xiaomi code. Accepts writes but nothing changes (tested).",
    0xE3: "Xiaomi code. Accepts writes but nothing changes (tested).",
    0xED: "Xiaomi code. Accepts writes but nothing changes (tested).",
    0xFD: "Xiaomi code. Accepts writes but nothing changes (tested).",
    0xFA: "Not a real setting: it repeats whatever the previous reply was (tested).",
    0xFF: "Repeats the previous reply; may also be a factory/service switch. Left alone on purpose.",
}

# settings in the monitor's own menu that it doesn't expose over DDC/CI (G34WQi)
JOYSTICK_ONLY = ["Picture mode (Standard, Energy saver, Movie, Low blue light)",
                 "Game mode and FPS / RPG / MOBA", "Response time", "Gamma", "Sharpness",
                 "Dark scene boost", "DCR", "Colour space (sRGB, DCI-P3, Native)", "Hue",
                 "Saturation", "FreeSync Premium", "Refresh-rate overlay", "Target (crosshair)",
                 "Backstrip lighting", "LED light", "Menu transparency and position",
                 "Split screen / picture-in-picture"]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


# --------------------------------------------------------------------------
# Windows display APIs: HDR (advanced colour), refresh rate, friendly name
# --------------------------------------------------------------------------

class WinDisplay:
    """HDR on/off and refresh-rate switching through Windows."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.c, self.w = ctypes, w
        u32 = ctypes.WinDLL("user32")

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", w.DWORD), ("HighPart", w.LONG)]

        class Header(ctypes.Structure):
            _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32),
                        ("adapterId", LUID), ("id", ctypes.c_uint32)]

        class Path(ctypes.Structure):
            _fields_ = [("srcAdapter", LUID), ("srcId", ctypes.c_uint32),
                        ("srcModeIdx", ctypes.c_uint32), ("srcFlags", ctypes.c_uint32),
                        ("tgtAdapter", LUID), ("tgtId", ctypes.c_uint32),
                        ("tgtModeIdx", ctypes.c_uint32), ("outputTech", ctypes.c_uint32),
                        ("rotation", ctypes.c_uint32), ("scaling", ctypes.c_uint32),
                        ("refreshNum", ctypes.c_uint32), ("refreshDen", ctypes.c_uint32),
                        ("scanline", ctypes.c_uint32), ("available", w.BOOL),
                        ("tgtFlags", ctypes.c_uint32), ("flags", ctypes.c_uint32)]

        class SourceName(ctypes.Structure):
            _fields_ = [("header", Header), ("gdiName", w.WCHAR * 32)]

        class TargetName(ctypes.Structure):
            _fields_ = [("header", Header), ("flags", ctypes.c_uint32),
                        ("outputTech", ctypes.c_uint32), ("mfg", ctypes.c_uint16),
                        ("product", ctypes.c_uint16), ("connector", ctypes.c_uint32),
                        ("friendly", w.WCHAR * 64), ("path", w.WCHAR * 128)]

        class ColorInfo(ctypes.Structure):
            _fields_ = [("header", Header), ("value", ctypes.c_uint32),
                        ("encoding", ctypes.c_uint32), ("bpc", ctypes.c_uint32)]

        class ColorInfo2(ctypes.Structure):   # Windows 11 24H2+: tells HDR apart from auto colour mgmt
            _fields_ = [("header", Header), ("value", ctypes.c_uint32),
                        ("encoding", ctypes.c_uint32), ("bpc", ctypes.c_uint32),
                        ("mode", ctypes.c_uint32)]

        class ColorSet(ctypes.Structure):
            _fields_ = [("header", Header), ("value", ctypes.c_uint32)]
        self.ColorInfo2 = ColorInfo2

        class DEVMODEW(ctypes.Structure):
            _fields_ = [("dmDeviceName", w.WCHAR * 32), ("dmSpecVersion", w.WORD),
                        ("dmDriverVersion", w.WORD), ("dmSize", w.WORD),
                        ("dmDriverExtra", w.WORD), ("dmFields", w.DWORD),
                        ("dmPositionX", w.LONG), ("dmPositionY", w.LONG),
                        ("dmDisplayOrientation", w.DWORD), ("dmDisplayFixedOutput", w.DWORD),
                        ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                        ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                        ("dmCollate", ctypes.c_short), ("dmFormName", w.WCHAR * 32),
                        ("dmLogPixels", w.WORD), ("dmBitsPerPel", w.DWORD),
                        ("dmPelsWidth", w.DWORD), ("dmPelsHeight", w.DWORD),
                        ("dmDisplayFlags", w.DWORD), ("dmDisplayFrequency", w.DWORD),
                        ("rest", w.DWORD * 8)]

        self.Header, self.Path, self.SourceName = Header, Path, SourceName
        self.TargetName, self.ColorInfo, self.ColorSet, self.DEVMODEW = \
            TargetName, ColorInfo, ColorSet, DEVMODEW
        self.u32 = u32
        u32.GetDisplayConfigBufferSizes.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                                    ctypes.POINTER(ctypes.c_uint32)]
        u32.QueryDisplayConfig.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                           ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
                                           ctypes.c_void_p, ctypes.c_void_p]
        u32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
        u32.DisplayConfigSetDeviceInfo.argtypes = [ctypes.c_void_p]
        u32.EnumDisplaySettingsW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(DEVMODEW)]
        u32.ChangeDisplaySettingsExW.argtypes = [w.LPCWSTR, ctypes.POINTER(DEVMODEW), w.HWND,
                                                 w.DWORD, ctypes.c_void_p]
        u32.ChangeDisplaySettingsExW.restype = w.LONG

    def _paths(self):
        c = self.c
        n_p, n_m = c.c_uint32(), c.c_uint32()
        if self.u32.GetDisplayConfigBufferSizes(2, c.byref(n_p), c.byref(n_m)):
            return []
        paths = (self.Path * n_p.value)()
        modes = (c.c_byte * (64 * max(n_m.value, 1)))()
        if self.u32.QueryDisplayConfig(2, c.byref(n_p), paths, c.byref(n_m), modes, None):
            return []
        return list(paths[:n_p.value])

    def _header(self, struct, typ, adapter, ident):
        s = struct()
        s.header.type, s.header.size = typ, self.c.sizeof(struct)
        s.header.adapterId, s.header.id = adapter, ident
        return s

    def _find(self, display):
        """Path whose GDI source name is \\\\.\\DISPLAYn."""
        for p in self._paths():
            src = self._header(self.SourceName, 1, p.srcAdapter, p.srcId)
            if self.u32.DisplayConfigGetDeviceInfo(self.c.byref(src)) == 0 and \
                    src.gdiName.upper() == "\\\\.\\" + display.upper():
                return p
        return None

    def info(self, display):
        out = {"friendly": None, "hdrSupported": False, "hdrOn": False, "bpc": None,
               "hz": None, "rates": [], "width": None, "height": None}
        p = self._find(display)
        if p is not None:
            tn = self._header(self.TargetName, 2, p.tgtAdapter, p.tgtId)
            if self.u32.DisplayConfigGetDeviceInfo(self.c.byref(tn)) == 0:
                out["friendly"] = tn.friendly or None
            ci2 = self._header(self.ColorInfo2, 15, p.tgtAdapter, p.tgtId)
            ci = self._header(self.ColorInfo, 9, p.tgtAdapter, p.tgtId)
            if self.u32.DisplayConfigGetDeviceInfo(self.c.byref(ci2)) == 0:
                out["hdrSupported"] = bool(ci2.value & 0x10)   # highDynamicRangeSupported
                out["hdrOn"] = bool(ci2.value & 0x20)          # highDynamicRangeUserEnabled
                out["bpc"] = ci2.bpc
            elif self.u32.DisplayConfigGetDeviceInfo(self.c.byref(ci)) == 0:   # older Windows
                out["hdrSupported"] = bool(ci.value & 1)
                out["hdrOn"] = bool(ci.value & 2)
                out["bpc"] = ci.bpc
        dev = "\\\\.\\" + display
        cur = self.DEVMODEW()
        cur.dmSize = self.c.sizeof(self.DEVMODEW)
        if self.u32.EnumDisplaySettingsW(dev, 0xFFFFFFFF, self.c.byref(cur)):   # ENUM_CURRENT_SETTINGS
            out.update(hz=cur.dmDisplayFrequency, width=cur.dmPelsWidth, height=cur.dmPelsHeight)
            rates, i = set(), 0
            dm = self.DEVMODEW()
            dm.dmSize = self.c.sizeof(self.DEVMODEW)
            while self.u32.EnumDisplaySettingsW(dev, i, self.c.byref(dm)):
                if dm.dmPelsWidth == cur.dmPelsWidth and dm.dmPelsHeight == cur.dmPelsHeight \
                        and dm.dmDisplayFrequency > 1:
                    rates.add(dm.dmDisplayFrequency)
                i += 1
            out["rates"] = sorted(rates)
        return out

    def set_hdr(self, display, on):
        p = self._find(display)
        if p is None:
            raise RuntimeError("display not found")
        # SET_HDR_STATE (16) on Windows 11 24H2+, else SET_ADVANCED_COLOR_STATE (10)
        for typ in (16, 10):
            cs = self._header(self.ColorSet, typ, p.tgtAdapter, p.tgtId)
            cs.value = 1 if on else 0
            if self.u32.DisplayConfigSetDeviceInfo(self.c.byref(cs)) == 0:
                return
        raise RuntimeError("Windows refused to change HDR")

    def set_hz(self, display, hz):
        dev = "\\\\.\\" + display
        dm = self.DEVMODEW()
        dm.dmSize = self.c.sizeof(self.DEVMODEW)
        if not self.u32.EnumDisplaySettingsW(dev, 0xFFFFFFFF, self.c.byref(dm)):
            raise RuntimeError("couldn't read display mode")
        dm.dmDisplayFrequency = int(hz)
        dm.dmFields = 0x400000   # DM_DISPLAYFREQUENCY
        r = self.u32.ChangeDisplaySettingsExW(dev, self.c.byref(dm), None, 1, None)
        if r != 0:
            raise RuntimeError(f"Windows refused {hz} Hz (code {r})")


class FakeDisplay:
    def __init__(self):
        self.hdr, self.hz = False, 180

    def info(self, display):
        return {"friendly": "Xiaomi G34WQi", "hdrSupported": True, "hdrOn": self.hdr,
                "bpc": 10 if self.hdr else 8, "hz": self.hz,
                "rates": [50, 60, 100, 120, 144, 165, 180], "width": 3440, "height": 1440}

    def set_hdr(self, display, on):
        self.hdr = on

    def set_hz(self, display, hz):
        self.hz = int(hz)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

class State:
    def __init__(self):
        self.monitors = [mc.FakeMonitor()] if DEMO else mc.list_monitors()
        self.display = FakeDisplay() if DEMO else WinDisplay()
        self.values = {}   # (monitor idx, code) -> [cur, max]
        saved = load_json(SCAN_FILE, {})   # codes found by earlier scans, per display
        self.extra = {k: set(saved.get(m.display, [])) for k, m in enumerate(self.monitors)}
        self.names = load_json(NAMES_FILE, {})
        self.scan_progress = None

    def mon(self, i):
        return self.monitors[int(i)]

    def is_g34(self, i):
        return G34WQI_SIG in (self.mon(i).capabilities().raw or "")

    def blocked(self, i):
        return {**BLOCKED, **G34WQI_BLOCKED} if self.is_g34(i) else BLOCKED

    def codes(self, i):
        caps = self.mon(i).capabilities()
        codes = set(caps.codes) | self.extra.get(i, set())
        if self.is_g34(i):
            # tested working on this model but not advertised: show them without a scan
            codes |= {0x6C, 0x6E, 0x70, 0xCA, 0xC0} | set(G34WQI_BLOCKED)
        return sorted(c for c in codes if c not in mc.HIDDEN)

    def read_all(self, i):
        m = self.mon(i)
        with DDC_LOCK:
            for c in self.codes(i):
                if c in mc.ACTIONS:
                    continue
                try:
                    self.values[(i, c)] = list(m.get(c))
                except mc.DDCError:
                    self.values.pop((i, c), None)

    def feature_list(self, i):
        caps = self.mon(i).capabilities()
        blocked = self.blocked(i)
        out = []
        for c in self.codes(i):
            listed = caps.codes.get(c)
            if c in mc.ACTIONS:
                kind = "action"
            elif c in mc.READ_ONLY:
                kind = "info"
            elif listed and c != 0x72:
                kind = "choice"
            else:
                kind = "range"
            cur, mx = self.values.get((i, c), [None, None])
            named = mc.VALUE_NAMES.get(c, {})
            if kind == "range" and named and mx and len(named) >= mx:
                # found by a scan, not advertised, but its values are well known (e.g. 0xCA)
                kind, listed = "choice", sorted(named)
            user = self.names.get(f"0x{c:02X}", {})
            known = c in mc.VCP_NAMES or c in caps.names
            cat = mc.CATEGORY_OF.get(c, "Vendor")
            if c in blocked:
                cat = "Hidden"
            elif user.get("category"):
                cat = user["category"]
            elif user.get("name"):
                cat = "Discovered"
            out.append({
                "code": c, "hex": f"0x{c:02X}", "kind": kind, "category": cat,
                "name": user.get("name") or mc.vcp_name(c, caps),
                "note": user.get("note", ""),
                "known": known or bool(user.get("name")),
                "userNamed": bool(user.get("name")),
                "advertised": c in caps.codes,
                "blocked": blocked.get(c),
                "options": [{"value": v, "label": mc.VALUE_NAMES.get(c, {}).get(v, f"Option {v}")}
                            for v in (listed or [])] if kind == "choice" else [],
                "value": cur, "max": mx,
            })
        return out

    def snapshot(self, i):
        m = self.mon(i)
        disp = {}
        try:
            disp = self.display.info(m.display)
        except Exception as e:   # Windows API trouble shouldn't kill the app
            disp = {"error": str(e)}
        return {
            "monitors": [{"index": k,
                          "label": ("Xiaomi G34WQi" if self.is_g34(k) else
                                    (self.display_name(k) or mon.label())),
                          "display": mon.display, "primary": mon.primary}
                         for k, mon in enumerate(self.monitors)],
            "index": i, "display": disp, "features": self.feature_list(i),
            "profiles": sorted(load_json(PROFILES_FILE, {}).keys()),
            "scan": self.scan_progress, "demo": DEMO,
            "joystickOnly": JOYSTICK_ONLY if self.is_g34(i) else [],
        }

    def display_name(self, k):
        try:
            return self.display.info(self.monitors[k].display).get("friendly")
        except Exception:
            return None

    def set(self, i, code, value):
        m = self.mon(i)
        with DDC_LOCK:
            m.set(code, value)
            try:
                self.values[(i, code)] = list(m.get(code))
            except mc.DDCError:
                self.values[(i, code)] = [value, self.values.get((i, code), [0, 0])[1]]
        return self.values[(i, code)]

    def scan(self, i):
        m = self.mon(i)
        with DDC_LOCK:
            try:
                found = {c: list(v) for c, v in
                         mc.scan(m, lambda c: setattr(self, "scan_progress", c)).items()}
            finally:
                self.scan_progress = None
        # keep codes found before: a single missed (flaky) read shouldn't hide a setting
        self.extra[i] = (self.extra.get(i, set()) | set(found)) - set(mc.ACTIONS)
        saved = load_json(SCAN_FILE, {})
        saved[m.display] = sorted(self.extra[i])
        save_json(SCAN_FILE, saved)
        for c, v in found.items():
            self.values[(i, c)] = v
        return len(found)


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

STATE = None
LAST_PING = [time.time()]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        LAST_PING[0] = time.time()
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "ui.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if path in ("/icon.png", "/favicon.ico"):
            name, ctype = ("icon.png", "image/png") if path == "/icon.png" else ("app.ico", "image/x-icon")
            try:
                with open(os.path.join(HERE, name), "rb") as fh:
                    return self._send(200, fh.read(), ctype)
            except OSError:
                return self._send(404, {"error": "no icon"})
        if path == "/api/ping":
            return self._send(200, {"ok": True, "scan": STATE.scan_progress})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        LAST_PING[0] = time.time()
        # only accept requests from our own page
        origin = self.headers.get("Origin", "")
        if origin and not origin.startswith(f"http://127.0.0.1:{PORT}"):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        route = self.path.split("?")[0]
        try:
            i = int(body.get("monitor", 0))
            if not 0 <= i < len(STATE.monitors):
                return self._send(400, {"error": f"no monitor {i}"})
            if route == "/api/state":
                if body.get("reread") or not any(k[0] == i for k in STATE.values):
                    STATE.read_all(i)
                return self._send(200, STATE.snapshot(i))
            if route == "/api/set":
                code = int(body["code"])
                blocked = STATE.blocked(i)
                if code in blocked:
                    return self._send(400, {"error": blocked[code]})
                return self._send(200, {"value": STATE.set(i, code, int(body["value"]))})
            if route == "/api/scan":
                n_found = STATE.scan(i)
                return self._send(200, {"found": n_found, **STATE.snapshot(i)})
            if route == "/api/hdr":
                STATE.display.set_hdr(STATE.mon(i).display, bool(body["on"]))
                time.sleep(1.0)
                return self._send(200, STATE.display.info(STATE.mon(i).display))
            if route == "/api/hz":
                STATE.display.set_hz(STATE.mon(i).display, int(body["hz"]))
                time.sleep(0.5)
                return self._send(200, STATE.display.info(STATE.mon(i).display))
            if route == "/api/name":
                key = f"0x{int(body['code']):02X}"
                entry = {k: body[k] for k in ("name", "note", "category") if body.get(k)}
                if entry:
                    STATE.names[key] = entry
                else:
                    STATE.names.pop(key, None)
                save_json(NAMES_FILE, STATE.names)
                return self._send(200, STATE.snapshot(i))
            if route == "/api/profile/save":
                name = str(body["name"]).strip()[:40]
                if not name:
                    return self._send(400, {"error": "Give the profile a name"})
                profs = load_json(PROFILES_FILE, {})
                # only settings we know the meaning of: unidentified vendor codes are left out
                # (0xFA on the G34WQi just echoes the previous read, so its "value" is junk)
                known = [f["code"] for f in STATE.feature_list(i) if f["known"] and not f["blocked"]]
                with DDC_LOCK:
                    settings = mc.read_profile(STATE.mon(i), known)
                for code in STATE.blocked(i):
                    settings.pop(f"0x{code:02X}", None)
                info = STATE.display.info(STATE.mon(i).display)
                profs[name] = {"settings": settings, "hdr": info.get("hdrOn"), "hz": info.get("hz")}
                save_json(PROFILES_FILE, profs)
                return self._send(200, STATE.snapshot(i))
            if route == "/api/profile/apply":
                prof = load_json(PROFILES_FILE, {})[body["name"]]
                disp = STATE.mon(i).display
                if prof.get("hz"):
                    try:
                        STATE.display.set_hz(disp, prof["hz"])
                    except Exception:
                        pass
                if prof.get("hdr") is not None:
                    try:
                        if STATE.display.info(disp).get("hdrOn") != prof["hdr"]:
                            STATE.display.set_hdr(disp, prof["hdr"])
                            time.sleep(1.5)
                    except Exception:
                        pass
                blocked = STATE.blocked(i)
                settings = {k: v for k, v in prof["settings"].items() if int(k, 16) not in blocked}
                with DDC_LOCK:
                    failed = mc.apply_profile(STATE.mon(i), settings)
                STATE.read_all(i)
                return self._send(200, {"failed": failed, **STATE.snapshot(i)})
            if route == "/api/profile/delete":
                profs = load_json(PROFILES_FILE, {})
                profs.pop(body["name"], None)
                save_json(PROFILES_FILE, profs)
                return self._send(200, STATE.snapshot(i))
        except KeyError as e:
            return self._send(400, {"error": f"missing or unknown: {e.args[0]}"})
        except (mc.DDCError, RuntimeError, ValueError, TypeError, IndexError) as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:   # never drop the connection: the page shows the message
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        return self._send(404, {"error": "unknown route"})


def open_window(url):
    cands = [shutil.which("msedge"),
             os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
             os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
             os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
             os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")]
    profile = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "MonitorControl", "window")
    for exe in cands:
        if exe and os.path.isfile(exe):
            # the page pings every 3 s to keep the server alive: stop Edge throttling
            # timers when the window is minimised or hidden
            subprocess.Popen([exe, f"--app={url}", "--window-size=1180,800",
                              f"--user-data-dir={profile}", "--no-first-run",
                              "--no-default-browser-check",
                              "--disable-background-timer-throttling",
                              "--disable-renderer-backgrounding",
                              "--disable-backgrounding-occluded-windows"])
            return
    webbrowser.open(url)


def shortcut_paths():
    desktop = os.path.join(os.environ["USERPROFILE"], "Desktop")
    try:   # the real Desktop folder (may be redirected, e.g. to OneDrive)
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:
            desktop = buf.value
    except Exception:
        pass
    start = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs")
    return [os.path.join(desktop, "Monitor Control.lnk"), os.path.join(start, "Monitor Control.lnk")]


def install_shortcuts(remove=False):
    """Desktop + Start menu shortcuts with the app icon (no console window)."""
    links = shortcut_paths()
    if remove:
        for p in links:
            if os.path.exists(p):
                os.remove(p)
                print("removed", p)
        return
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(w):
        exe = w
    ps = ["$s = New-Object -ComObject WScript.Shell"]
    for p in links:
        ps += [f"$l = $s.CreateShortcut('{p}')", f"$l.TargetPath = '{exe}'",
               f"$l.Arguments = '\"{os.path.join(HERE, 'app.py')}\"'",
               f"$l.WorkingDirectory = '{HERE}'", f"$l.IconLocation = '{os.path.join(HERE, 'app.ico')},0'",
               "$l.Description = 'Control your monitor: brightness, colour, HDR, refresh rate'",
               "$l.Save()"]
    subprocess.run(["powershell", "-NoProfile", "-Command", "; ".join(ps)], check=True)
    for p in links:
        print(("created " if os.path.exists(p) else "FAILED  ") + p)


def main():
    global STATE
    if "--install" in sys.argv or "--uninstall" in sys.argv:
        return install_shortcuts(remove="--uninstall" in sys.argv)
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # already running: just bring up another window
        if "--no-window" not in sys.argv:
            open_window(url)
        return
    STATE = State()
    if not STATE.monitors:
        STATE = None
        srv.server_close()
        msg = ("No DDC/CI monitor found. Turn on DDC/CI in the monitor's menu "
               "and connect it straight to the PC.")
        if mc.IS_WIN:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Monitor Control", 0x30)
        print(msg)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if "--no-window" not in sys.argv:
        open_window(url)
    # quit when the window has been closed for a while (75 s: longer than the once-a-minute
    # timer rate browsers fall back to for hidden pages, in case throttling still kicks in)
    while time.time() - LAST_PING[0] < 75:
        time.sleep(2)
    srv.shutdown()
    for m in STATE.monitors:
        m.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        err = traceback.format_exc()
        with open(os.path.join(HERE, "error_log.txt"), "w") as fh:
            fh.write(err)
        if mc.IS_WIN:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "Monitor Control hit an error. Details are in "
                                             "error_log.txt in the app folder.\n\n" + err[-600:],
                                             "Monitor Control", 0x10)
        raise
