"""
Windows backend: DDC/CI through dxva2.dll, HDR and refresh rate through
Windows' display APIs, the Edge app window and Start-menu shortcuts.

Moved here unchanged from monitor_control.py and app.py when the Ubuntu
version was added; only imported on Windows.
"""

import ctypes
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from ctypes import wintypes

from monitor_core import BaseMonitor, DDCError, parse_capabilities

HERE = os.path.dirname(os.path.abspath(__file__))

# --------------------------------------------------------------------------
# Windows DDC/CI backend (dxva2.dll)
# --------------------------------------------------------------------------

class PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [("hPhysicalMonitor", wintypes.HANDLE),
                ("szPhysicalMonitorDescription", wintypes.WCHAR * 128)]

class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32)]

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dxva2 = ctypes.WinDLL("dxva2", use_last_error=True)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                     ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
_user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                        MONITORENUMPROC, wintypes.LPARAM]
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
_dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR,
                                                           ctypes.POINTER(wintypes.DWORD)]
_dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [wintypes.HMONITOR, wintypes.DWORD,
                                                   ctypes.POINTER(PHYSICAL_MONITOR)]
_dxva2.DestroyPhysicalMonitor.argtypes = [wintypes.HANDLE]
_dxva2.GetCapabilitiesStringLength.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_dxva2.CapabilitiesRequestAndCapabilitiesReply.argtypes = [wintypes.HANDLE, ctypes.c_char_p,
                                                           wintypes.DWORD]
_dxva2.GetVCPFeatureAndVCPFeatureReply.argtypes = [
    wintypes.HANDLE, wintypes.BYTE, ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
_dxva2.SetVCPFeature.argtypes = [wintypes.HANDLE, wintypes.BYTE, wintypes.DWORD]
for _f in ("GetNumberOfPhysicalMonitorsFromHMONITOR", "GetPhysicalMonitorsFromHMONITOR",
           "DestroyPhysicalMonitor", "GetCapabilitiesStringLength",
           "CapabilitiesRequestAndCapabilitiesReply", "GetVCPFeatureAndVCPFeatureReply",
           "SetVCPFeature"):
    getattr(_dxva2, _f).restype = wintypes.BOOL


class Monitor(BaseMonitor):
    """One physical monitor reachable over DDC/CI."""

    def _call(self, fn, *args, retries=3):
        for attempt in range(retries):
            with self.lock:
                ok = fn(*args)
            if ok:
                return True
            time.sleep(0.05 * (attempt + 1))
        return False

    def get(self, code, retries=3):
        typ, cur, mx = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        if not self._call(_dxva2.GetVCPFeatureAndVCPFeatureReply, self.handle, code,
                          ctypes.byref(typ), ctypes.byref(cur), ctypes.byref(mx),
                          retries=retries):
            raise DDCError(f"no reply for 0x{code:02X}")
        return cur.value, mx.value

    def set(self, code, value):
        if not self._call(_dxva2.SetVCPFeature, self.handle, code, int(value)):
            raise DDCError(f"monitor rejected 0x{code:02X} = {value}")
        time.sleep(0.05)   # MCCS: give the monitor 50 ms after a write

    def capabilities(self):
        if self._caps is None:
            raw = ""
            n = wintypes.DWORD()
            if self._call(_dxva2.GetCapabilitiesStringLength, self.handle, ctypes.byref(n)) and n.value:
                buf = ctypes.create_string_buffer(n.value)
                if self._call(_dxva2.CapabilitiesRequestAndCapabilitiesReply, self.handle, buf, n.value):
                    raw = buf.value.decode("ascii", "replace")
            self._caps = parse_capabilities(raw)
        return self._caps

    def close(self):
        _dxva2.DestroyPhysicalMonitor(self.handle)


def list_monitors():
    hmons = []

    @MONITORENUMPROC
    def _cb(hmon, hdc, rect, lparam):
        hmons.append(hmon)
        return True

    _user32.EnumDisplayMonitors(None, None, _cb, 0)
    monitors = []
    for hmon in hmons:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        _user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        count = wintypes.DWORD()
        if not _dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or not count.value:
            continue
        arr = (PHYSICAL_MONITOR * count.value)()
        if not _dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
            continue
        for pm in arr:
            monitors.append(Monitor(pm.hPhysicalMonitor, pm.szPhysicalMonitorDescription,
                                    info.szDevice.replace("\\\\.\\", ""), bool(info.dwFlags & 1)))
    return monitors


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


Display = WinDisplay


# --------------------------------------------------------------------------
# App window, shortcuts, dialogs
# --------------------------------------------------------------------------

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


def show_warning(msg):
    ctypes.windll.user32.MessageBoxW(None, msg, "Monitor Control", 0x30)


def show_error(err):
    ctypes.windll.user32.MessageBoxW(None, "Monitor Control hit an error. Details are in "
                                     "error_log.txt in the app folder.\n\n" + err[-600:],
                                     "Monitor Control", 0x10)


def no_monitor_hint():
    return ""


def ui_text():
    """Wording overrides for ui.html: none, the page's own text is the Windows text."""
    return {}


def set_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
