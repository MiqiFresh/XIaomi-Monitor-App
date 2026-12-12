# Ubuntu port: progress

Branch `ubuntu-support` (not merged into main). Committed as Miqdad Abdurrauf
<MiqiFresh@users.noreply.github.com>, no Claude attribution.

## Starting state (needed for Stage 4)
- `original_state.json` in the repo folder (not committed): all 40 readable VCP values + max,
  refresh 180 Hz at 3440x1440, HDR off (unsupported on GNOME 46), bus 14, DP-1.
- `_backup/monitors.xml`: copy of `~/.config/monitors.xml` (still unchanged).
- profiles.json / scan_results.json / setting_names.json didn't exist (fresh clone): delete any.

## Done
- Stage 1: PARITY.md committed.
- Stage 2: monitor_core.py + backend_windows.py (moved unchanged) + backend_linux.py, ui.html OS
  wording, install_ubuntu.sh. User ran the installer: ddcutil installed, i2c group + udev rule,
  no NVIDIA fix needed (monitor on Intel), .desktop entries created.
- Stage 3 so far: CLI --list/--caps/--get/--scan OK; set/read-back/restore OK for 0x10 0x12 0x62
  0x14 0x16 0x18 0x1A 0x6C 0x6E 0x70; server: 30/30 route checks (twice); blocked codes refused
  (13/13, tested on a --demo server so a failed refusal can't reach the monitor); HDR refused
  with reason; Hz 180->165->180 OK.

## Bugs found and fixed
1. ddcutil is ~0.34 s per call: scan took 3 min. Added batched read-ahead (`plan()`, no-op on
   Windows): scan 52 s, startup 4 s.
2. Persistent Mutter apply (method 2) makes GNOME show "Keep these display settings?" and roll
   back after 20 s. Now method 1 (temporary): instant, no dialog, lasts until logout/replug.
3. After a mode switch the G34WQi drops DDC/CI until ~3.7 s later: profile writes failed
   (0x16 missing). Linux backend now waits 4 s after a mode switch.

## Next
- Stage 3: --install, launch from app menu, window + server start, second launch reuses the
  server, --uninstall, --install again. Tick off PARITY.md.
- Stage 4: restore from original_state.json, verify every value, delete test files +
  original_state.json + _backup, README Ubuntu section, commit, push, report.
- Test scripts live in the session scratchpad only (not in the repo).
