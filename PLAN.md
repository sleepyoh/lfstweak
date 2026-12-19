# Plan

Goal: a single-player tweak tool for Live for Speed 0.8D on Linux (Wine/Proton via Blacksail),
like the old LFS Tweak tools for 0.7: change engine size, cylinders/layout, rev limit, idle,
car weight and similar, per car, and keep those settings between sessions.

All existing tweak tools target 0.7 and use fixed memory addresses, which break with every
LFS build. This tool finds its data by signature instead, so it should survive small updates.

## Approach

- **Memory access:** a daemon launches LFS itself (yama `ptrace_scope=1` only allows editing
  descendants) and serves commands on a unix socket. Commands live in `cmds.py`, which is
  hot-reloaded, so development doesn't need LFS restarts.
- **Finding car data:** every car's engine is built into a heap "engine object" when the car
  loads. It's found by a constant (`f32 0.0002`) next to plausible idle/displacement/cylinder
  values. Demo cars (XFG, XRG, FBM) also have a source definition block in LFS.exe's `.data`.
- **Changing it:** live edits to the engine object, using scaling rules learned by comparing
  LFS's own rebuilds (see NOTES.md). For demo cars, editing the definition block and reloading
  the car makes LFS rebuild everything itself.
- **Verifying:** LFS OutSim telemetry (`MaxTorqueAtVel`) gives the real torque curve while
  driving, so every tweak is measured, not guessed.

## Status (2026-12-19, end of day)

Working app: `lfstweak.py start` (or the "lfstweak" app menu entry) launches LFS with InSim and opens
the tweak page at http://127.0.0.1:8099/. Profiles per car (profiles.json), applied live and again
after every rebuild. Verified hands-off on all 20 cars (`test_allcars.py`, `test_tyreshots.py`).

| Setting | Status |
|---|---|
| Cylinders / engine layout (sound) | 17/20 via sound copies; FBM, RAC, RB4 have none, but the user hears the RB4 change anyway (FBM/RAC unconfirmed) |
| Engine size (+ inertia, engine mass) | exact vs LFS's own builds |
| Rev limit, idle, power %, cam | verified |
| Turbo on/off + boost | 20/20, real boost |
| Clutch strength + never overheats | verified (user test + 20/20) |
| Hold tyre temperature, no tyre wear | 20/20, F9 69-71 C at 70 C target |
| Steering lock (garage max, up to 60, LFS cap) | code patch of LFS's per-car max function; off = LFS limits |
| Weight (+ inertia) | 20/20 (+200 kg set, +197..+221 measured) |
| Tweaks on/off master switch, measured torque/power chart, live telemetry | done |

## Known gaps / ideas

1. Engine sound for FBM and RAC: check by ear (RB4 confirmed changing without a sound copy).
2. Peak torque/power boxes are estimates until a setting has been driven (then measured).
3. "BETA: CRC CHANGED" messages appear when lfstweak writes live state (clutch/tyre holds, only
   when values drift).
4. Ideas: tyre grip, drag/top speed, engine inertia (rev response).
5. Tests: `test_allcars.py` (every setting, every car, AI driver; restores user profiles),
   `test_tyreshots.py spawn|hold T` (F9 screenshots grid).

Out of scope: multiplayer, anything to do with unlocking or licensed content.
