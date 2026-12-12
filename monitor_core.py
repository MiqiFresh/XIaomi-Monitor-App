"""
Shared monitor knowledge and DDC/CI logic, used on every OS.

MCCS tables, capabilities parsing, the demo monitor and the operations the
app and the command line share (scan, profiles). The OS-specific parts live
in backend_windows.py (dxva2) and backend_linux.py (ddcutil).
"""

import re
import threading
import time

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
# Monitor base (the backends add get / set / capabilities)
# --------------------------------------------------------------------------

class DDCError(Exception):
    pass


class BaseMonitor:
    """One physical monitor reachable over DDC/CI."""

    def __init__(self, handle, description, display, primary):
        self.handle = handle
        self.description = description
        self.display = display
        self.primary = primary
        self.lock = threading.Lock()
        self._caps = None

    def label(self):
        model = self._caps.model if self._caps and self._caps.model else self.description
        return f"{model}  [{self.display}{', primary' if self.primary else ''}]"

    def plan(self, codes):
        """Codes about to be read in this order. Lets a slow backend (ddcutil) read them in
        batches; does nothing on Windows or in the demo."""

    def close(self):
        pass


class FakeMonitor(BaseMonitor):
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
    monitor.plan([c for c in range(256) if c not in HIDDEN])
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
    monitor.plan(missed)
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
