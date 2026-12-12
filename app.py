"""
Monitor Control - app window.

Runs a small local server (only reachable from this PC) and opens the
interface in an app window (Microsoft Edge on Windows, Chromium / Chrome /
Edge on Linux). Uses monitor_control.py for the DDC/CI talking, and the OS
backend (backend_windows.py / backend_linux.py) for HDR, refresh rate, the
window and shortcuts.

    pythonw app.py          normal start (the .bat does this; python3 app.py on Linux)
    python app.py --demo    fake monitor, for trying the interface
    python app.py --no-window          server only
    python app.py --install / --uninstall   Desktop + Start-menu / app-menu shortcuts
"""

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import monitor_control as mc  # noqa: E402

backend = mc.backend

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
        self.display = FakeDisplay() if DEMO else backend.Display()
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
            m.plan([c for c in self.codes(i) if c not in mc.ACTIONS])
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
        except Exception as e:   # display API trouble shouldn't kill the app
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
            "text": backend.ui_text(),   # OS wording for the page ({} on Windows)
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



def main():
    global STATE
    if "--install" in sys.argv or "--uninstall" in sys.argv:
        return backend.install_shortcuts(remove="--uninstall" in sys.argv)
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # already running: just bring up another window
        if "--no-window" not in sys.argv:
            backend.open_window(url)
        return
    STATE = State()
    if not STATE.monitors:
        STATE = None
        srv.server_close()
        msg = ("No DDC/CI monitor found. Turn on DDC/CI in the monitor's menu "
               "and connect it straight to the PC.") + backend.no_monitor_hint()
        backend.show_warning(msg)   # message box on Windows, zenity on Linux
        if mc.IS_WIN:
            print(msg)              # (the Linux dialog prints it already)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if "--no-window" not in sys.argv:
        backend.open_window(url)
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
        backend.show_error(err)
        raise
