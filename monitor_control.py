#!/usr/bin/env python3
"""
Monitor Control - change your monitor's settings from the PC over DDC/CI,
instead of using the joystick/buttons on the back.

Built for the Xiaomi Curved Gaming Monitor G34WQi 2026, but works with any
monitor that has DDC/CI switched on. Windows (dxva2) and Linux (ddcutil).
Standard library only (no pip installs needed).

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
import os
import queue
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitor_core import *  # noqa: E402,F401,F403  shared MCCS knowledge + operations

IS_WIN = sys.platform == "win32"

# the OS-specific part: dxva2 on Windows, ddcutil everywhere else
if IS_WIN:
    import backend_windows as backend  # noqa: E402
else:
    import backend_linux as backend  # noqa: E402

Monitor = backend.Monitor
list_monitors = backend.list_monitors


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

def run_gui(monitors):
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    if IS_WIN:
        backend.set_dpi_awareness()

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
        raise SystemExit("No DDC/CI monitors found. Is DDC/CI turned on in the monitor's menu?"
                         + backend.no_monitor_hint())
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
