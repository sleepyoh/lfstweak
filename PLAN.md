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

## Status

| Feature | Status |
|---|---|
| Memory access, scanner, dump/search tools | done |
| InSim link, AI-driven hands-off tests (`verify_size.py`, `harness.py`) | done |
| OutSim telemetry, torque curve, mass from tyre loads | done |
| Engine size (`size`) | verified against LFS's own build (fields exact, curve within ~0.1%) |
| Rev limit | verified (earlier on track) |
| Idle | verified live (AI parked via IS_AIC) |
| Power % | verified: curve x exactly p |
| Rev range % | measured: moves the power band (cam-like); peak summaries estimated |
| Turbo boost (turbo cars) | verified: live boost and real engine torque follow it |
| Master on/off switch | done |
| Safety | layout check before writes; never writes to a rebuilt / changed-model object |
| Weight | verified: physics mass from tyre loads |
| Car registry: engine object -> PLID by position, rebuild detection | done |
| Per-car profiles, auto re-apply after rebuild | done (profiles.json) |
| Web UI (daemon, port 8099) | done: sliders, profiles, measured curves, live telemetry |
| Clutch | 'never overheats' switch (clutch temperature E+0x74 held at 0); strength not found, not needed when cool |
| Turbo on/off | done (flag bit E-0x14) |
| Cylinders / layout | done (engine object + 2 sound copies; verified by ear) |
| Steering lock | done (live setup copy E-0x1AD0, 5-90 deg) |
| Tyre heat / wear switches | open: temperature state not found yet (see NOTES) |
| Player's own car | verified (joined player mapped as "you", profile applied, AI untouched) |

## Next steps

1. You driving: feel, and whether anything behaves differently from the AI tests.
2. Inertia fields +0x2C8/+0x2CC (engine mass x r^2): scale with engine mass delta.
3. More tweaks worth finding: tyre grip (wheel blocks known, no single grip value found yet),
   drag/top speed, engine inertia (rev response), steering lock / brake torque beyond garage limits.
4. Launcher: one command that starts the daemon and opens the UI.
5. Robustness: signature checks are in place (layout check before any write); keep offsets in
   tweaks.py only.

Out of scope: multiplayer, anything to do with unlocking or licensed content.
