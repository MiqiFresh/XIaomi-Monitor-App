#!/usr/bin/env python3
"""
Monitor Control - change your monitor's settings from the PC over DDC/CI,
instead of using the joystick/buttons on the back.

Built for the Xiaomi Curved Gaming Monitor G34WQi 2026, but works with any
monitor that has DDC/CI switched on. Windows only. Standard library only
(no pip installs needed).

The app asks the monitor which settings it supports (its "capabilities
string") and builds a control for every one of them, including Xiaomi's
own vendor-specific codes. "Scan all codes" probes all 256 codes for any
hidden settings the monitor doesn't advertise.

Usage
    python monitor_control.py                     open the app
    python monitor_control.py --list              list monitors + supported codes
    python monitor_control.py --caps              print the raw capabilities string
    python monitor_control.py --get 10            read a setting (code in hex: 10 = brightness)
    python monitor_control.py --set 10 40         write a setting (value in decimal)
    python monitor_control.py --scan              probe all 256 codes
    python monitor_control.py --save-profile gaming.json
    python monitor_control.py --apply-profile gaming.json
    add --monitor N to pick a monitor when you have more than one (default 0)
    python monitor_control.py --demo              try the app with a fake monitor
"""

import argparse
import json
import queue
import re
import sys
import threading
import time

IS_WIN = sys.platform == "win32"

# --------------------------------------------------------------------------
# MCCS (Monitor Control Command Set) knowledge
# --------------------------------------------------------------------------

VCP_NAMES = {
    0x02: "New control value", 0x0E: "Clock (VGA only)", 0x3E: "Clock phase (VGA only)", 0x04: "Restore factory defaults",
    0x05: "Restore factory brightness/contrast", 0x06: "Restore factory geometry",
    0x08: "Restore factory colour", 0x0B: "Colour temp increment",
    0x0C: "Colour temperature", 0x10: "Brightness", 0x12: "Contrast",
    0x14: "Colour preset", 0x16: "Red gain", 0x18: "Green gain", 0x1A: "Blue gain",
    0x1E: "Auto setup", 0x20: "Horizontal position", 0x30: "Vertical position",
    0x52: "Active control", 0x54: "Performance preservation",
    0x59: "Red saturation", 0x5A: "Yellow saturation", 0x5B: "Green saturation",
    0x5C: "Cyan saturation", 0x5D: "Blue saturation", 0x5E: "Magenta saturation",
    0x60: "Input source", 0x62: "Speaker volume",
    0x6C: "Red black level", 0x6E: "Green black level", 0x70: "Blue black level",
    0x72: "Gamma", 0x86: "Display scaling", 0x87: "Sharpness",
    0x8A: "Colour saturation", 0x8D: "Audio mute", 0x90: "Hue",
    0x9B: "Red hue", 0x9C: "Yellow hue", 0x9D: "Green hue", 0x9E: "Cyan hue",
    0x9F: "Blue hue", 0xA0: "Magenta hue", 0xAA: "Screen orientation",
    0xAC: "Horizontal frequency", 0xAE: "Vertical frequency (refresh)",
    0xB2: "Subpixel layout", 0xB6: "Display technology", 0xC0: "Usage time (hours)",
    0xC6: "Application enable key", 0xC8: "Controller type", 0xC9: "Firmware level",
    0xCA: "OSD / button lock", 0xCC: "OSD language", 0xD6: "Power mode",
    0xDA: "Scan mode", 0xDB: "Image mode", 0xDC: "Picture mode",
    0xDF: "MCCS version",
}

VALUE_NAMES = {
    0x14: {0x01: "sRGB", 0x02: "Native", 0x03: "4000K", 0x04: "Warm", 0x05: "Normal",
           0x06: "7500K", 0x07: "8200K", 0x08: "Cool", 0x09: "10000K",
           0x0A: "11500K", 0x0B: "User", 0x0C: "User 2", 0x0D: "User 3"},
    0x60: {0x01: "VGA 1", 0x02: "VGA 2", 0x03: "DVI 1", 0x04: "DVI 2",
           0x0F: "DisplayPort 1", 0x10: "DisplayPort 2", 0x11: "HDMI 1",
           0x12: "HDMI 2", 0x1B: "USB-C"},
    0xD6: {0x01: "On", 0x02: "Standby", 0x03: "Suspend", 0x04: "Off (soft)",
           0x05: "Off (hard)"},
    0x8D: {0x01: "Muted", 0x02: "Unmuted"},
    0xAA: {0x01: "0°", 0x02: "90°", 0x03: "180°", 0x04: "270°"},
    0xCA: {0x01: "OSD disabled", 0x02: "OSD enabled"},
    0xCC: {0x01: "Chinese (Trad.)", 0x02: "English", 0x03: "French", 0x04: "German",
           0x05: "Italian", 0x06: "Japanese", 0x07: "Korean", 0x08: "Portuguese",
           0x09: "Russian", 0x0A: "Spanish", 0x0B: "Swedish", 0x0C: "Turkish",
           0x0D: "Chinese (Simpl.)", 0x0E: "Portuguese (BR)", 0x0F: "Arabic",
           0x10: "Bulgarian", 0x11: "Croatian", 0x12: "Czech", 0x13: "Danish",
           0x14: "Dutch", 0x15: "Estonian", 0x16: "Finnish", 0x17: "Greek",
           0x18: "Hebrew", 0x19: "Hindi", 0x1A: "Hungarian", 0x1B: "Latvian",
           0x1C: "Lithuanian", 0x1D: "Norwegian", 0x1E: "Polish", 0x1F: "Romanian",
           0x20: "Serbian", 0x21: "Slovak", 0x22: "Slovenian", 0x23: "Thai",
           0x24: "Ukrainian", 0x25: "Vietnamese"},
    0xDC: {0x00: "Standard", 0x01: "Productivity", 0x02: "Mixed", 0x03: "Movie",
           0x04: "User", 0x05: "Games", 0x06: "Sports", 0x07: "Professional",
           0x08: "Standard (mid)", 0x09: "Standard (high)", 0x0A: "Demo",
           0xF0: "Dynamic contrast"},
}

ACTIONS = {0x04, 0x05, 0x06, 0x08, 0x1E}              # write-only "do it" commands
READ_ONLY = {0xAC, 0xAE, 0xB2, 0xB6, 0xC0, 0xC8, 0xC9, 0xDF}
HIDDEN = {0x02, 0x0B, 0x52, 0x54, 0xC6}               # protocol plumbing, not settings
CONFIRM = {0x60: "Switching input can blank this screen if the new input has no signal.",
           0xD6: "Turning the monitor off over DDC/CI may need the power button to wake it.",
           0xCA: "Disabling the OSD locks the monitor's own menu."}
NO_PROFILE = {0x60, 0xD6, 0xCA}                       # never saved in profiles
PROFILE_FIRST = [0xDC, 0xDB, 0x14]                    # presets reset other values: apply first
USER_PRESETS = {0x0B, 0x0C, 0x0D}                     # 0x14 values where RGB gains apply

CATEGORY_OF = {}
for _c in (0x10, 0x12, 0x87, 0x8A, 0x90, 0x72, 0xDC, 0xDB, 0x86, 0xDA, 0x20, 0x30):
    CATEGORY_OF[_c] = "Picture"
for _c in (0x0C, 0x14, 0x16, 0x18, 0x1A, 0x6C, 0x6E, 0x70, *range(0x59, 0x5F), *range(0x9B, 0xA1)):
    CATEGORY_OF[_c] = "Colour"
for _c in (0x60, 0x62, 0x8D):
    CATEGORY_OF[_c] = "Input & Audio"
for _c in (0xD6, 0xCC, 0xCA, 0xAA, *ACTIONS):
    CATEGORY_OF[_c] = "System"
for _c in READ_ONLY:
    CATEGORY_OF[_c] = "Info"
TAB_ORDER = ["Picture", "Colour", "Input & Audio", "Xiaomi / vendor", "System", "Info"]


def vcp_name(code, caps=None):
    if caps and code in caps.names:
        return caps.names[code]
    if code in VCP_NAMES:
        return VCP_NAMES[code]
    if code >= 0xE0:
        return f"Vendor setting 0x{code:02X}"
    return f"Setting 0x{code:02X}"


def value_label(code, value):
    name = VALUE_NAMES.get(code, {}).get(value)
    return f"{name} (0x{value:02X})" if name else f"0x{value:02X} ({value})"


# --------------------------------------------------------------------------
# Capabilities string parsing
# --------------------------------------------------------------------------

class Caps:
    def __init__(self, raw=""):
        self.raw = raw
        self.model = None
        self.codes = {}   # code -> list of allowed values ([] = continuous / unspecified)
        self.names = {}   # vendor-supplied names from vcpname(...)


def _section(text, key):
    """Return the inside of key( ... ) with balanced parentheses, or None."""
    m = re.search(r"(?<![A-Za-z_])" + re.escape(key) + r"\(", text)
    if not m:
        return None
    depth, start = 1, m.end()
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[start:i]
    return text[start:]


def parse_capabilities(raw):
    caps = Caps(raw or "")
    if not raw:
        return caps
    m = re.search(r"model\(([^()]*)\)", raw)
    if m:
        caps.model = m.group(1).strip()
    body = _section(raw, "vcp")
    if body:
        depth, last = 0, None
        for tok in re.findall(r"[0-9A-Fa-f]{2}|\(|\)", body):
            if tok == "(":
                depth += 1
            elif tok == ")":
                depth = max(0, depth - 1)
            elif depth == 0:
                last = int(tok, 16)
                caps.codes.setdefault(last, [])
            elif depth == 1 and last is not None:
                # some monitors (the G34WQi does) list a code twice: don't double its options
                v = int(tok, 16)
                if v not in caps.codes[last]:
                    caps.codes[last].append(v)
    names = _section(raw, "vcpname")
    if names:
        for code, name in re.findall(r"([0-9A-Fa-f]{2})\s*\(([^()]*)\)", names):
            caps.names[int(code, 16)] = name.strip()
    return caps


class Feature:
    def __init__(self, code, kind, values, caps=None):
        self.code = code
        self.kind = kind          # "range" | "choice" | "action" | "info"
        self.values = values
        self.name = vcp_name(code, caps)
        self.category = CATEGORY_OF.get(code, "Xiaomi / vendor")


def build_features(caps):
    feats = []
    for code, vals in sorted(caps.codes.items()):
        if code in HIDDEN:
            continue
        if code in ACTIONS:
            kind = "action"
        elif code in READ_ONLY:
            kind = "info"
        elif vals and code != 0x72:      # gamma lists are encoded, treat as raw
            kind = "choice"
        else:
            kind = "range"
        feats.append(Feature(code, kind, vals, caps))
    return feats


# --------------------------------------------------------------------------
# Windows DDC/CI backend (dxva2.dll)
# --------------------------------------------------------------------------

class DDCError(Exception):
    pass


if IS_WIN:
    import ctypes
    from ctypes import wintypes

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


class Monitor:
    """One physical monitor reachable over DDC/CI."""

    def __init__(self, handle, description, display, primary):
        self.handle = handle
        self.description = description
        self.display = display
        self.primary = primary
        self.lock = threading.Lock()
        self._caps = None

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

    def label(self):
        model = self._caps.model if self._caps and self._caps.model else self.description
        return f"{model}  [{self.display}{', primary' if self.primary else ''}]"

    def close(self):
        if IS_WIN:
            _dxva2.DestroyPhysicalMonitor(self.handle)


def list_monitors():
    if not IS_WIN:
        raise SystemExit("DDC/CI control needs Windows. Use --demo to preview the app.")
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


class FakeMonitor(Monitor):
    """Pretend monitor for --demo (lets you see the app without DDC/CI)."""

    # the real G34WQi capabilities string
    RAW = ("(prot(monitor)type(lcd)MStarcmds(01 02 03 07 0C E3 F3)vcp(02 04 05 08 10 12 "
           "14(04 05 08 0B) 16 18 1A 52 60( 11 12 0F 10) 62 AC AE B2 B6 CC(01 02 03 04 05 06 "
           "07 08 09 0A 0F 14 18 1E)C6 C8 C9 D6(01 04 05)CC(01 02 03 04 05 06 07 08 09 0A 0F "
           "14 18 1E) DF FD)mccs_ver(2.1)mswhql(1))")

    def __init__(self):
        super().__init__(None, "Demo monitor", "DISPLAY1", True)
        self.state = {0x10: (70, 100), 0x12: (50, 100), 0x14: (0x05, 0x0B), 0x16: (50, 100),
                      0x18: (50, 100), 0x1A: (50, 100), 0x60: (0x0F, 0x12), 0x62: (30, 100),
                      0x87: (5, 10), 0x8D: (2, 2), 0xAC: (2223, 0xFFFF), 0xAE: (18000, 0xFFFF),
                      0xB6: (3, 8), 0xC8: (0x12, 0xFF), 0xC9: (0x0103, 0xFFFF), 0xB2: (1, 8),
                      0xCC: (2, 0x25), 0xD6: (1, 5), 0xDF: (0x0201, 0xFFFF),
                      0x0E: (50, 100), 0x3E: (50, 100), 0xA8: (0, 1), 0xB4: (1, 2),
                      0xE3: (0, 1), 0xED: (1, 1), 0xFA: (0, 1), 0xFD: (116, 255), 0xFF: (0, 1)}

    def get(self, code, retries=3):
        time.sleep(0.01)
        if code not in self.state:
            raise DDCError(f"no reply for 0x{code:02X}")
        return self.state[code]

    def set(self, code, value):
        time.sleep(0.02)
        mx = self.state.get(code, (0, 0xFFFF))[1]
        self.state[code] = (int(value), mx)

    def capabilities(self):
        if self._caps is None:
            self._caps = parse_capabilities(self.RAW)
        return self._caps

    def close(self):
        pass


# --------------------------------------------------------------------------
# Shared operations (used by both the app and the command line)
# --------------------------------------------------------------------------

def scan(monitor, progress=None):
    found, missed = {}, []
    for code in range(256):
        if progress:
            progress(code)
        if code in HIDDEN:
            continue
        try:
            found[code] = monitor.get(code, retries=1)
        except DDCError:
            missed.append(code)
    # DDC/CI replies get lost now and then: give every silent code one more try
    for code in missed:
        if progress:
            progress(code)
        try:
            found[code] = monitor.get(code, retries=1)
        except DDCError:
            pass
    return dict(sorted(found.items()))


def read_profile(monitor, codes):
    out = {}
    for code in codes:
        if code in NO_PROFILE or code in ACTIONS or code in READ_ONLY or code in HIDDEN:
            continue
        try:
            out[f"0x{code:02X}"] = monitor.get(code)[0]
        except DDCError:
            pass
    return out


def apply_profile(monitor, settings):
    items = {int(k, 16): int(v) for k, v in settings.items()}
    if 0x14 in items and items[0x14] not in USER_PRESETS:
        # RGB gains only work in a User colour preset; writing them in another preset is
        # ignored or nudges the stored value (seen on the G34WQi), so skip them
        for c in (0x16, 0x18, 0x1A):
            items.pop(c, None)
    order = [c for c in PROFILE_FIRST if c in items] + \
            sorted(c for c in items if c not in PROFILE_FIRST)
    failed = []
    for code in order:
        try:
            monitor.set(code, items[code])
            if code in PROFILE_FIRST:
                time.sleep(0.3)   # let the preset settle before fine-tuning
        except DDCError:
            failed.append(code)
    return failed


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

def run_gui(monitors):
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    if IS_WIN:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    class ScrollFrame(ttk.Frame):
        def __init__(self, parent):
            super().__init__(parent)
            canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
            bar = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
            self.inner = ttk.Frame(canvas)
            self.inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
            win = canvas.create_window((0, 0), window=self.inner, anchor="nw")
            canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
            canvas.configure(yscrollcommand=bar.set)
            canvas.pack(side="left", fill="both", expand=True)
            bar.pack(side="right", fill="y")
            wheel = lambda e: canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")
            self.inner.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", wheel))
            self.inner.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
            self.inner.columnconfigure(1, weight=1)

    class Row:
        def __init__(self, app, parent, feat, r):
            self.app, self.feat, self.code = app, feat, feat.code
            self.current, self.max = None, None
            ttk.Label(parent, text=feat.name).grid(row=r, column=0, sticky="w", padx=(8, 12), pady=4)
            ttk.Label(parent, text=f"0x{feat.code:02X}", foreground="#888").grid(row=r, column=3, padx=6)
            if feat.kind == "range":
                self.var = tk.IntVar(value=0)
                self.scale = tk.Scale(parent, from_=0, to=100, orient="horizontal", showvalue=0,
                                      variable=self.var, command=self._slid, state="disabled")
                self.scale.grid(row=r, column=1, sticky="ew", pady=4)
                self.entry = ttk.Spinbox(parent, from_=0, to=65535, width=7, textvariable=self.var,
                                         command=lambda: self._commit(self.var.get()))
                self.entry.grid(row=r, column=2, padx=6)
                self.entry.bind("<Return>", lambda e: self._commit(self.var.get()))
            elif feat.kind == "choice":
                self.labels = [value_label(self.code, v) for v in feat.values]
                self.combo = ttk.Combobox(parent, values=self.labels, state="readonly")
                self.combo.grid(row=r, column=1, columnspan=2, sticky="ew", pady=4)
                self.combo.bind("<<ComboboxSelected>>", self._picked)
            elif feat.kind == "action":
                ttk.Button(parent, text="Run", command=self._action).grid(row=r, column=1, sticky="w", pady=4)
            else:
                self.info = ttk.Label(parent, text="…")
                self.info.grid(row=r, column=1, columnspan=2, sticky="w", pady=4)

        def show(self, cur, mx):
            self.current, self.max = cur, mx
            k = self.feat.kind
            if k == "range":
                self.scale.configure(state="normal", to=max(mx, 1))
                self.var.set(cur)
            elif k == "choice":
                if cur in self.feat.values:
                    self.combo.current(self.feat.values.index(cur))
                else:
                    self.combo.set(value_label(self.code, cur) + "  (current)")
            elif k == "info":
                if self.code == 0xAE:
                    txt = f"{cur / 100:.2f} Hz"
                elif self.code == 0xAC:
                    txt = f"{cur / 100:.2f} kHz"
                elif self.code in (0xC9, 0xDF):
                    txt = f"{cur >> 8}.{cur & 0xFF}"
                else:
                    txt = str(cur)
                self.info.configure(text=txt)

        def _slid(self, _):
            v = self.var.get()
            if v == self.current:      # programmatic update, not the user
                return
            self.current = v
            self.app.debounced_set(self.code, v)

        def _commit(self, v):
            try:
                self.app.set_value(self.code, int(v), reread=False)
            except (ValueError, tk.TclError):
                pass

        def _picked(self, _):
            self.app.set_value(self.code, self.feat.values[self.combo.current()], reread=True)

        def _action(self):
            if messagebox.askyesno("Confirm", f"Run “{self.feat.name}” on the monitor?"):
                self.app.set_value(self.code, 1, reread=False, then_refresh=True)

    class App:
        def __init__(self, root):
            self.root, self.monitors, self.mon = root, monitors, None
            self.rows, self._after = {}, {}
            self.jobs, self.uiq = queue.Queue(), queue.Queue()
            threading.Thread(target=self._worker, daemon=True).start()

            root.title("Monitor Control")
            root.geometry("920x640")
            top = ttk.Frame(root, padding=8)
            top.pack(fill="x")
            self.pick = ttk.Combobox(top, state="readonly", width=34,
                                     values=[m.label() for m in monitors])
            self.pick.pack(side="left")
            self.pick.bind("<<ComboboxSelected>>", lambda e: self.select(self.pick.current()))
            for text, cmd in (("Refresh", self.refresh), ("Scan all codes", self.scan),
                              ("Save profile", self.save_profile), ("Load profile", self.load_profile),
                              ("Raw caps", self.show_caps)):
                ttk.Button(top, text=text, command=cmd).pack(side="left", padx=(6, 0))
            self.tabs = ttk.Notebook(root)
            self.tabs.pack(fill="both", expand=True, padx=8)
            self.status_var = tk.StringVar(value="")
            ttk.Label(root, textvariable=self.status_var, anchor="w", padding=(10, 4)).pack(fill="x")
            root.after(30, self._pump)
            self.pick.current(0)
            self.select(0)

        # background worker: DDC/CI is slow (~50 ms per call), keep the UI responsive
        def run(self, fn, done=None):
            self.jobs.put((fn, done))

        def _worker(self):
            while True:
                fn, done = self.jobs.get()
                try:
                    res = fn()
                except Exception as e:
                    self.uiq.put((self.status, (f"Error: {e}",)))
                    continue
                if done:
                    self.uiq.put((done, (res,)))

        def _pump(self):
            try:
                while True:
                    cb, args = self.uiq.get_nowait()
                    cb(*args)
            except queue.Empty:
                pass
            self.root.after(30, self._pump)

        def status(self, text):
            self.status_var.set(text)

        def ui(self, cb, *args):
            self.uiq.put((cb, args))

        # monitor + tabs
        def select(self, i):
            self.mon = self.monitors[i]
            for t in self.tabs.tabs():
                self.tabs.forget(t)
            self.rows = {}
            self.status("Asking the monitor what it supports…")
            mon = self.mon
            self.run(mon.capabilities, lambda caps: self._caps_ready(mon, caps))

        def _caps_ready(self, mon, caps):
            if mon is not self.mon:
                return
            self.pick.configure(values=[m.label() for m in self.monitors])
            self.pick.current(self.monitors.index(mon))
            feats = build_features(caps)
            if not feats:
                f = ttk.Frame(self.tabs, padding=20)
                ttk.Label(f, wraplength=600, justify="left", text=(
                    "The monitor didn't send a capabilities list.\n\n"
                    "1. Turn on DDC/CI in the monitor's own menu (usually under System / Other).\n"
                    "2. Connect with DisplayPort or HDMI straight to the graphics card "
                    "(docks and some adapters block DDC/CI).\n"
                    "3. Press “Scan all codes” to probe every setting directly.")).pack(anchor="w")
                self.tabs.add(f, text="Help")
                self.status("No capabilities received.")
                return
            self._add_features(feats)
            self.refresh()

        def _add_features(self, feats):
            frames = {}
            for t in self.tabs.tabs():
                frames[self.tabs.tab(t, "text")] = self.root.nametowidget(t)
            for name in TAB_ORDER:
                if name in frames or not any(f.category == name and f.code not in self.rows for f in feats):
                    continue
                sf = ScrollFrame(self.tabs)
                if name == "Xiaomi / vendor":
                    ttk.Label(sf.inner, foreground="#a05000", wraplength=620, text=(
                        "Codes Xiaomi doesn't document (HDR, overdrive, FreeSync, low blue light… often "
                        "live here). Change one, watch the monitor's menu to see what it does, and "
                        "rename it in VENDOR_NAMES at the top of the script.")).grid(
                        row=0, column=0, columnspan=4, sticky="w", padx=8, pady=(8, 4))
                frames[name] = sf
                self.tabs.add(sf, text=name)
            # re-order tabs
            for idx, name in enumerate(n for n in TAB_ORDER if n in frames):
                self.tabs.insert(idx, frames[name])
            for f in feats:
                if f.code in self.rows:
                    continue
                inner = frames[f.category].inner
                self.rows[f.code] = Row(self, inner, f, inner.grid_size()[1] + 1)

        def refresh(self):
            mon, codes = self.mon, [c for c, r in self.rows.items() if r.feat.kind != "action"]
            self.status("Reading current values…")

            def job():
                bad = 0
                for c in codes:
                    try:
                        cur, mx = mon.get(c)
                        self.ui(self.rows[c].show, cur, mx)
                    except DDCError:
                        bad += 1
                return bad
            self.run(job, lambda bad: self.status(
                f"Ready. {len(codes) - bad} settings read" + (f", {bad} didn't answer." if bad else ".")))

        # writing values
        def debounced_set(self, code, value):
            if code in self._after:
                self.root.after_cancel(self._after[code])
            self._after[code] = self.root.after(150, lambda: self.set_value(code, value, reread=False))

        def set_value(self, code, value, reread=True, then_refresh=False):
            if code in CONFIRM and not messagebox.askyesno("Confirm", CONFIRM[code] + "\n\nContinue?"):
                self.refresh()
                return
            mon, row = self.mon, self.rows.get(code)

            def job():
                mon.set(code, value)
                return mon.get(code) if reread else None

            def done(res):
                if res and row:
                    row.show(*res)
                name = row.feat.name if row else f"0x{code:02X}"
                self.status(f"{name} → {value_label(code, value) if code in VALUE_NAMES else value}")
                if then_refresh:
                    self.refresh()
            self.run(job, done)

        # extras
        def scan(self):
            if not messagebox.askyesno("Scan", "Probe all 256 codes? Takes 15-60 seconds. "
                                               "Reading is harmless; nothing is changed."):
                return
            mon = self.mon
            self.run(lambda: scan(mon, lambda c: self.ui(self.status, f"Scanning 0x{c:02X}…")),
                     lambda found: self._scan_done(mon, found))

        def _scan_done(self, mon, found):
            new = [Feature(c, "info" if c in READ_ONLY else "range", [], mon.capabilities())
                   for c in sorted(found) if c not in self.rows and c not in ACTIONS]
            self._add_features(new)
            for c, (cur, mx) in found.items():
                if c in self.rows:
                    self.rows[c].show(cur, mx)
            self.status(f"Scan done: {len(found)} codes answer, {len(new)} weren't advertised.")

        def save_profile(self):
            path = filedialog.asksaveasfilename(defaultextension=".json",
                                                filetypes=[("Profile", "*.json")])
            if not path:
                return
            mon, codes = self.mon, list(self.rows)

            def job():
                data = {"monitor": mon.label(), "settings": read_profile(mon, codes)}
                with open(path, "w") as fh:
                    json.dump(data, fh, indent=2)
                return len(data["settings"])
            self.run(job, lambda n: self.status(f"Saved {n} settings to {path}"))

        def load_profile(self):
            path = filedialog.askopenfilename(filetypes=[("Profile", "*.json")])
            if not path:
                return
            with open(path) as fh:
                settings = json.load(fh)["settings"]
            mon = self.mon
            self.run(lambda: apply_profile(mon, settings), lambda failed: (
                self.status("Profile applied." if not failed else
                            "Profile applied; rejected: " + ", ".join(f"0x{c:02X}" for c in failed)),
                self.refresh()))

        def show_caps(self):
            w = tk.Toplevel(self.root)
            w.title("Capabilities string")
            t = tk.Text(w, wrap="word", width=90, height=20)
            t.insert("1.0", self.mon.capabilities().raw or "(none received)")
            t.pack(fill="both", expand=True)

    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if IS_WIN else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


# Rename vendor codes here once you find out what they do, e.g. {0xE1: "Overdrive"}
VENDOR_NAMES = {}
VCP_NAMES.update(VENDOR_NAMES)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Control monitor settings over DDC/CI.")
    ap.add_argument("--monitor", type=int, default=0, help="monitor index (see --list)")
    ap.add_argument("--list", action="store_true", help="list monitors and their settings")
    ap.add_argument("--caps", action="store_true", help="print the raw capabilities string")
    ap.add_argument("--get", metavar="CODE", help="read a VCP code (hex, e.g. 10)")
    ap.add_argument("--set", nargs=2, metavar=("CODE", "VALUE"), help="write VCP code (hex) = value (decimal)")
    ap.add_argument("--scan", action="store_true", help="probe all 256 codes")
    ap.add_argument("--save-profile", metavar="FILE")
    ap.add_argument("--apply-profile", metavar="FILE")
    ap.add_argument("--demo", action="store_true", help="use a fake monitor")
    a = ap.parse_args()

    monitors = [FakeMonitor()] if a.demo else list_monitors()
    if not monitors:
        raise SystemExit("No DDC/CI monitors found. Is DDC/CI turned on in the monitor's menu?")
    cli = a.list or a.caps or a.get or a.set or a.scan or a.save_profile or a.apply_profile
    try:
        if not cli:
            run_gui(monitors)
            return
        if a.list:
            for i, m in enumerate(monitors):
                caps = m.capabilities()
                print(f"[{i}] {m.label()}")
                for f in build_features(caps):
                    extra = " options: " + ", ".join(value_label(f.code, v) for v in f.values) if f.values else ""
                    print(f"     0x{f.code:02X}  {f.name:<32} {f.kind}{extra}")
            return
        mon = monitors[a.monitor]
        if a.caps:
            print(mon.capabilities().raw or "(none received)")
        if a.get:
            code = int(a.get, 16)
            cur, mx = mon.get(code)
            print(f"0x{code:02X} {vcp_name(code)}: {cur} (max {mx})")
        if a.set:
            v = a.set[1].strip().lower()
            try:   # decimal (leading zeros fine, e.g. 05), or 0x.. hex
                val = int(v, 16) if v.startswith("0x") else int(v, 10)
            except ValueError:
                raise SystemExit(f"Value must be a number, e.g. 40 or 0x0B (got {a.set[1]!r})")
            code = int(a.set[0], 16)
            mon.set(code, val)
            print(f"0x{code:02X} {vcp_name(code)} set to {val}")
        if a.scan:
            for code, (cur, mx) in scan(mon).items():
                print(f"0x{code:02X}  {vcp_name(code, mon.capabilities()):<32} {cur} (max {mx})")
        if a.save_profile:
            codes = list(mon.capabilities().codes) or list(range(256))
            data = {"monitor": mon.label(), "settings": read_profile(mon, codes)}
            with open(a.save_profile, "w") as fh:
                json.dump(data, fh, indent=2)
            print(f"Saved {len(data['settings'])} settings to {a.save_profile}")
        if a.apply_profile:
            with open(a.apply_profile) as fh:
                failed = apply_profile(mon, json.load(fh)["settings"])
            print("Applied." if not failed else "Rejected: " + ", ".join(f"0x{c:02X}" for c in failed))
    except DDCError as e:
        raise SystemExit(f"DDC/CI error: {e}")
    finally:
        for m in monitors:
            m.close()


if __name__ == "__main__":
    main()
