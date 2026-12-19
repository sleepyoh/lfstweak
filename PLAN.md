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
| InSim link, AI-driven hands-off tests (`verify_size.py`) | done |
| OutSim telemetry + torque curve (`curve`) | done |
| Find engine objects (`engines`) | done |
| Rev limit, live | done, verified on track |
| Engine size, live, any car (`size`) | verified hands-off at 1.95 L (`verify_size.py`): physics fields exact, torque curve matches LFS's own build. Gaps: +0x2C8/+0x2CC inertia (~3%), summaries ~0.2% |
| Engine size via definition block (demo cars) | done, verified |
| Car weight | field found (total + parts), live effect not verified |
| Clutch capacity | not found; needed so big engines don't slip |
| Cylinders / layout | fields found (u8 cyl, u8 layout); physics/sound effect untested |
| Tweak UI | not started |
| Saved per-car profiles, auto re-apply | not started |

## Next steps

1. **`size` leftovers:** scale +0x2C8/+0x2CC with the added engine mass (needs the rule for other
   cars: try a second car through `verify_size.py`), and run it on a non-demo car if possible.
2. **Verify live weight, hands-off:** AI car + IS_AIC (full throttle, fixed gear) for a pull at stock
   and changed total mass; compare acceleration against torque at the same rpm (OutSim gives both).
3. **Find clutch capacity:** XFG holds 250 Nm and slips at 288 Nm. Bracket it with live
   torque steps, then search for a static value in that range near the car object.
4. **Cylinders/layout:** test the u8 fields in the engine object and in the (probable) engine
   sound buffer; check what changes (sound, mass, torque).
5. **Engine-to-car mapping:** tell which engine object belongs to the player's car (name nearby,
   or match OutSim rpm against each engine's state).
6. **Tweak UI:** local web page served by the daemon (no Tk on this system). Pick car, sliders for
   engine size/rev limit/idle/weight, live torque curve from OutSim.
7. **Profiles:** save tweaks per car (JSON), re-apply automatically when LFS rebuilds a car
   (rejoining the track, restarting LFS).
8. **Robustness:** re-find everything by signature after LFS updates; keep the offset table in one
   place; refuse to write when a signature check fails.

Out of scope: multiplayer, anything to do with unlocking or licensed content.
