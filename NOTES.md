# LFS 0.8D memory notes

LFS.exe: 32-bit, ASLR (loads at a different base each run; seen at 0x7ab20000).
Sections: .text RVA 0x1000, .rdata 0x204000, .data 0x23f000 (17 MiB incl. BSS).
Input: DirectInput8 only.

## Car definition block (demo cars only: XFG, XRG, FBM)

Lives in LFS.exe .data, filled the first time a car is loaded, kept for the session.
Find it by the name `"XFG\0"` followed by a plausible mass float. Offsets from the name:

| off | type | XFG | XRG | FBM | meaning |
|---|---|---|---|---|---|
| -0x04 | u8 | 2 | 1 | 1 | drive? (2 = FWD, 1 = RWD) |
| +0x00 | char[4] | XFG | XRG | FBM | name |
| +0x04 | f32 | 942.3 | 1151 | 465 | mass label (display only) |
| +0x08 | f32 | 85.6 | 104.5 | 104.7 | power kW label (display only) |
| +0x0C | f32 | 129.7 | 186.8 | 125.3 | torque Nm label (display only) |
| +0x14 | f32 | 45 | 65 | 42 | fuel tank L |
| +0x18 | i32 | 12 | 12 | 12 | ? |
| +0x1C | i32 | 16 | 16 | 16 | valves? |
| +0x20 | f32 | 1298 | 1800 | 1171 | displacement cc — **used** (Info + physics change on reload) |
| +0x24 | u8,u8 | 4,0 | 4,0 | 4,0 | cylinders, layout (0 inline, 1 flat?) |
| +0x28 | f32 | 1 | 1 | 1 | ? (FZ50: 0.9) |
| +0x2C | f32 | 0.4 | 0.4 | 0.6 | torque curve shape? |
| +0x30 | f32 | .119 | .122 | .130 | inertia? |
| +0x34 | f32 | 1.6 | 1.6 | 2.11 | torque curve shape? |
| +0x3C | f32 | 837.8 | 733 | 963 | rev limit rad/s — **used** (verified on track) |
| +0x40 | f32 | .96 | .9 | 1.2 | ? |
| +0x44 | f32 | 1.4e-10 | | 1.2e-10 | friction? |
| +0x48 | f32 | 1.2e-6 | | 8e-7 | friction? |
| +0x4C | f32 | 104.7 | 104.7 | 209.4 | idle rad/s |
| +0x50 | i32 | 2 | 2 | 1 | number of setup presets that follow |

Edits here take effect when the car is reloaded (pick another car and back).
Label fields (+0x04..+0x0C) change nothing. Mass is a sum of parts computed elsewhere.

## Engine object (all cars; heap, rebuilt whenever the car is (re)loaded)

Signature: f32 0.0002 (bytes `17b75139`) at E, idle rad/s at E-4. Offsets from E:

| off | XFG 2.6L edit | FZ50 | meaning |
|---|---|---|---|
| -0x04 | 104.71 | 104.71 | idle rad/s |
| +0x00 | 0.0002 | 0.0002 | constant (signature) |
| +0x04 | 2596.8 | 3600 | displacement cc |
| +0x08 | 4,0 | 6,1 | cylinders u8, layout u8 |
| +0x0C | 1 | 0.9 | |
| +0x10 | 1 | 1 | |
| +0x14 | 0.4 | 0.6 | |
| +0x18 | 0.119 | 0.150 | inertia? |
| +0x1C | 1.6 | 3.04 | |
| +0x24 | 994.84 | 837.76 | rev limit rad/s — **live edit works** (FZ50 hit 9500) |
| +0x28 | 0.96 | 1.52 | |
| +0x2C/+0x30 | 1.4e-10, 1.2e-6 | same | friction? |
| +0x5C.. | | | computed: peak power W, rpm (rad/s), peak torque... |

Live displacement edit: effect unconfirmed (driver felt maybe more power). Verify with OutSim MaxTorqueAtVel.

## Ptrace

yama ptrace_scope=1: the daemon must be an ancestor of LFS.exe, so it launches LFS (blacksail run Lfs LFS) and is a child subreaper.

## Session 2026-12-14 findings (engine object offsets from E = signature address)

Live engine size change (verified on XFG: live 1.3->2.6 matched LFS's own 2.6 L build exactly,
249.6 Nm, 126.6 kW @ ~5380 rpm). For displacement factor k:

| off | XFG 1.3 | XFG 2.6 | rule |
|---|---|---|---|
| E-0x0C | 5.972e-5 | 2.3888e-4 | x k^2 |
| E-0x08 | 0.07359 | 0.23363 | x k^(5/3) |
| E+0x04 | 1298.4 | 2596.8 | displacement (cosmetic live) |
| E+0x34 | 518.62 | 998.44 | = 4 x peak torque (FZ50 1568.2 = 4 x 392.05 too) |
| E+0x44 | 154.11 | 308.21 | torque scale = f14_static(0.11869) x disp -> x k |
| E+0x4C | 650.1 | 515.99 | x k^(-1/3) |
| E+0x50 | 595.93 | 472.99 | x k^(-1/3) |
| E+0x5C | 85603 | 126595 | peak power W (summary) |
| E+0x60 | 736.3 | 562.9 | peak power rad/s (summary) |
| E+0x64 | 129.66 | 249.61 | peak torque Nm (summary) |
| E+0x68 | 569.4 | 435.2 | peak torque rad/s (summary) |
| E+0x6C | 206.05 | 654.18 | x k^(5/3) |

Fields that drift while driving (live state, don't edit): E+0x38, E+0x40.
Live torque sensitivity probes: x2 on E+0x44 -> ~2.45x torque at 7000 rpm; x2 on E+0x4C -> torque collapses.

Mass (static, in same car object): E+0x27C engine mass (64.92 -> 129.84, x k), E+0x280 (19.48 -> 38.95, x k),
E+0x298 (38.95 -> 77.90, x k), E+0x29C TOTAL mass (942.3 -> 1065.6). E+0x2C8/E+0x2CC x1.059 (inertia-ish, mass-derived).
Live total-mass edit: NOT YET VERIFIED (set XFG to 1600 kg at end of session, no pull done).

Clutch: LFS does NOT rescale it with displacement. XFG clutch holds 250 Nm, slips at 288 Nm.
FZ50 slipped at ~945 Nm. Clutch capacity field not found yet (no static field changed with the rebuild).

Rev limit E+0x24: live edit works (FZ50 hit 9500 rpm).

OutSim: enabled in cfg.txt (Mode 1, port 30001, Opts 1ff; backup cfg.txt.bak-before-outsim).
`curve SECS` gives the torque curve from MaxTorqueAtVel. FZ50 stock: 392 Nm @ 5000, 360 hp @ ~7500.

Non-demo cars: the physics source definition is not in memory as plain floats (decoded, used, freed).
Buffer with disp/cyl/layout/rev + thousands of numbers (2 copies) is probably the engine SOUND model:
editing its cylinder/layout bytes might change the sound (untested).

## Next
1. Verify live mass edit (pull with 1600 kg, compare accel vs torque at same rpm).
2. Find clutch capacity.
3. Build the tweak UI (local web page served by the daemon): pick engine, set size/rev/idle/mass, save per-car profiles, auto re-apply when a car is rebuilt.
4. Test cylinder/layout edits on the sound buffer.

## Session 2026-12-19: InSim automation, `size` verified at 1.95 L

InSim works in single player (LFS launched with `/insim=29999`, InSim 10). Hands-off test loop:
`/sp`, `/track BL1`, `/car XFG`, `/ai` on the setup screen, then **`/ready`** starts the race
(`/restart` is "processed" on the setup screen but does nothing). `/end` goes back to setup,
`/clear` only works there. `/ai` during a race adds an AI from the pits.
OutSim reports the viewed car, AI included, but **only in driver or custom view**
(IS_SCC InGameCam 3). IS_AII gives an AI car's gear, rpm (field is rpm), speed, position.

E+0x40 is live torque (goes negative off throttle): only the running engine's changes, which
tells it apart from stale engine objects.

`verify_size.py 1950 XFG 45` (LFS's own 1950 cc build vs stock + live `size 1950`):
all physics fields exact, torque curve within ~0.1% (bin noise). Summaries +0x5C..+0x68 within
0.1-0.26% (power-law fit). **+0x2C8 / +0x2CC (= 100 x +0x2C8) are not scaled by `size`**: LFS adds
~0.0979 per kg of added engine mass on the XFG (201.226 -> 207.287 for +61.9 kg), so probably a
moment of inertia (engine mass x r^2, r ~ 0.31 m). Per-car, so it needs a rule or per-car calibration.

## Session 2026-12-19 (later): mass, power, idle, clutch, brakes

- **Physics mass = E-0x1970** (copy at E-0x19B8) = display mass E+0x29C + 70 kg driver; checked on
  XFG XRG FBM FZ5 RB4 UF1 LX6. E-0x1CD8 = base + fuel, recomputed every frame. Writing E-0x1970
  live changes the physics mass at once (OutSim tyre loads: 1012 -> 1395 kg for base 1400).
  E+0x29C alone does nothing (display/summary only). Mass check: `mass` command
  (median of tyre load / (g + vertical accel), ~±0.5%).
- **Power %**: scaling E+0x44 (torque scale) and the friction terms E-0x0C, E-0x08 by p scales the
  measured torque curve by exactly p at every rpm (x1.500 from 4000 to 7500 rpm).
- **Idle E-0x04**: live edit works; stationary rpm = ~0.93 x the idle value (stock 1000 -> 950).
- **Clutch**: no clutch slip on the XFG up to ~500 Nm (engine vs driven-wheel speed ratio constant
  to 0.1%). The earlier "slips at 288 Nm" was tyre wheelspin. Not a limit in the tool's size range.
- **Brakes**: max brake torque per wheel at E-0x1750, E-0x1210 (front), E-0xCD0, E-0x790 (rear),
  0x540 apart (wheel blocks); copies at E+0x1640 (front) / E+0x131C (rear). FZ50 1610/830, XFG 270
  all round. Garage setup already sets brake strength, so not a tweak yet.
- **Car position** E-0x140 (3 x i32, 1 m = 65536) matches IS_MCI: used to map engine objects to PLIDs.
- InSim: `/ready` starts a single-player race from setup; a stray "Enter message" dialog can block
  it (STA flag DIALOG): IS_SCH Escape closes it. IS_AIC takes over an AI car (throttle/brake work);
  `reset_inputs` leaves it parked and `stop_control` switches the engine off: the AI doesn't resume.
- **Turbo boost**: turbo cars have +0x0C = boost (bar) and +0x10 = 1 + boost (XRT 0.85/1.85,
  RB4/FXO 0.75/1.75; MRT 0.2/1.2). Live boost (+0x9C/+0xA0/+0xA4) follows +0x0C; real torque (E+0x40
  at full throttle) +36% with +0x0C 0.85 -> 1.5, +44% with +0x10 raised too. +0x10 alone only changes
  the reported MaxTorqueAtVel. Turbo-only fields: +0x54, +0x58, +0x98 (spool?).
- Engine block per car (E-0x40..E+0xC0, 9 cars) compared side by side: +0x0C/+0x10/+0x14/+0x1C/+0x28
  are curve-shape constants from the car definition; +0x7C..+0xAC live state.
- **Rev range**: E+0x4C and E+0x50 x r move the power band (cam-like). XFG r = 1.25: torque peak
  5500 -> 6250 rpm (x1.136 = r^0.57), peak torque x0.921 (r^-0.37), more top-end torque.
- **Wheel blocks** (0x540 apart, first around E-0x1B80..E-0x1640): setup copies (spring 22600/33500,
  bump/rebound damping, brake torque at E-0x1750), tyre radius E-0x1720 (XFG 0.283 m, FZ50 0.3226 m),
  tyre stiffness-like values E-0x1730/-0x172C/-0x1728, then repeated live contact data. No single
  grip coefficient found.

## Session 2026-12-19 (evening): turbo flag, clutch heat

- **Turbo on/off flag: E-0x14 bit 0** (i32: 13 on turbo cars, 12 on NA). Setting it on the XFG plus
  boost fields (+0x0C 0.75, +0x10 1.75) and the RB4 spool constants (+0x54 0.03494, +0x58 1.853e-6,
  +0x98 1.55e4) gives real live boost (0.74 bar) and +43% torque. Clearing it on a turbo car stops the
  turbo simulation but the live boost value (+0x9C/+0xA0/+0xA4) freezes at its last value: zero it.
  E-0x5C bit 0 also differs (367 vs 366) but setting it cut torque: unknown, leave alone.
- **Clutch temperature: E+0x74** (0 = cool, 1 = red on the F9 display; fresh cars ~0.005). Verified by
  writing 0.9: the F9 "CT" bar went red at once. A hot clutch slips badly (XFG at the limiter in 5th at
  20 km/h); it cools slowly (~0.003/s parked). Overheating, not clutch capacity, is what limits big
  power: no slip up to 500 Nm while the clutch is cool.
- Per-wheel pairs falling while parked: E-0x13C4/-0x13C0 (+0x540 per wheel): probably brake heat.
- Wheel-block repeated values ~24000-24700 fall while parked: probably tyre temperatures (F9 shows
  per-tyre inner/middle/outer temps, e.g. 29/29/29 C).
- **+0x98 is the LIVE turbo speed**, not a constant (XRT 18 at idle, ~12450 at speed). Writing it every
  tick reset the spool (XRT stuck at 0.2 bar). Turbo constants are only +0x54 and +0x58.
- Turbo removed from the XRT (flag off, +0x0C/+0x10 = 1/1, live boost zeroed): 318 -> 149 Nm at 4-5k;
  back on: 322 Nm. Turbo added to the XFG (flag, 0.75 bar, RB4 +0x54/+0x58): 124 -> 185 Nm at 5-6k.
  After a turbo is switched off LFS stops updating live boost and keeps applying the last value:
  lfstweak zeroes +0x9C/+0xA0/+0xA4 on every on -> off transition.
- Clutch heat hold (E+0x74 = 0 every 0.5 s tick) keeps the clutch at ~0.001 under hard driving.
- **Steering lock** (not solved): XFG lock 30 deg = OutSim InputSteer 0.5236 rad at full input
  (wheels 28.2/32.4 deg, Ackermann). E+0xE0 = 30 is a copy (no effect live or on respawn). A setup
  block in .set file layout (SRSETT, 132 bytes: +0x10 brake strength f32, +0x18 steer lock u8,
  +0x19 parallel steer, +0x38/+0x60 springs) found in memory (XFG: 0x05F3F8EC this session); editing
  its lock byte did nothing for the AI car, even after a respawn. AI cars may use their own lock:
  needs a test with the player's car and real steering input.
- Tyre temperatures (not solved): F9 shows inner/middle/outer per tyre. Not found as f32 C, f32 K
  or f64 C among changing values; a block of temperature-like arrays around 0x18BE6000 (stride 0x60)
  is a copy/history (writing 90 there changed nothing).
- **Cylinders/layout**: E+0x08 cyl u8, E+0x09 layout u8 (0 inline, 1 flat, 2 V: BF1/FO8 V8,
  FZ5/FZR flat-6, FXO/FXR flat-4). The engine sound model keeps two heap copies of
  [f32 displacement, cyl, layout, 0, 0, f32 = E+0x0C]; writing cyl/layout there (and in the engine
  object) changes the sound live: user heard 1-cyl, V6 and flat-4 as clearly different.
- **Steering lock SOLVED: E-0x1AD0** (u8 degrees) = lock byte (+0x18) of the car's live setup copy at
  E-0x1AE8 (.set layout: +0x10 brake strength f32, +0x38/+0x60 springs). Live: XFG 30 -> 45/50/70 deg
  input, wheels follow (Ackermann); survives respawn. The second car copy at E+0x450 does nothing.
  Same offset on XRT (36), FZ5 (36), BF1 (20), UF1 (30), FOX (20). 11 setup copies exist in memory
  (templates, saved setups). The garage also writes it, so lfstweak only writes it while set.
- **Tyre heat/wear (still open)**: the per-wheel values in the car object follow tyre temperature but
  are recomputed every frame from hidden state (writes overwritten): the triples (~0.0085, ~24400-25500)
  per wheel block line up with the F9 inner/middle/outer readings tyre by tyre (front-right gradient
  47/43/38 C <-> 25413/25261/25129), but not linearly; E-0x13C4/-0x13C0 (+0x540 per wheel) and
  E-0x1730 (+0x540, rises even when parked) are also derived. Ruled out as the stored temperature:
  f32 C, f32 K, f64 C, f64 K among changing values; a heap block of smooth increasing sequences around
  0x2A76F000 is a lookup table. Wear: no per-wheel value that only moves while driving was found in the
  car object (+-0x8000). Next idea: the tyre state may live in a separate heap object referenced by a
  pointer from the wheel block; follow pointers out of the wheel blocks.

## Session 2026-12-19 (night): CRC messages, mapping bug, player mass

- "BETA: CRC CHANGED <n>" (LFS 0.8D beta build) is printed when car data changes between physics
  steps from outside, i.e. on our writes. Constant while driving because the clutch-heat hold reset
  the temperature twice a second. Now: clutch reset only above 0.25, and holds skip writes when the
  value is already there.
- **Player's car: physics mass = display mass** (driver not included in E-0x1970/-0x19B8), AI cars
  have +70. The layout check rejected the player's real car, and the position mapping then picked a
  leftover object of an earlier car (XRT) at the same spot and wrote XRG values into it. Fixed: driver
  offset 0 or 70 accepted and kept per car; mapping requires the object's stock engine to match the
  model's known stock (displacement, torque/cc, rev limit) and the newest object wins.
- Sound-copy search matched other cars' engine objects (same displacement pattern): now skips
  anything with the engine signature (f32 0.0002) in front.
- Steering garage maximum: not stored as 45 (u8/f32/rad) in the XRG car object or its demo
  definition block. Calculated or in a global table.
- Garage steering slider: LFS.exe .data 0x7ADAEAA8.. (this session) holds the garage slider
  descriptor i32 [min 10, max 30 (XFG) / 45 (FZ50, XRG), 110, 0]. LFS recomputes it from the selected
  car every frame (writing 60 is reset at once). The per-car source isn't a byte or float that changes
  between cars (each car keeps its own value); not found. Garage ranges from the user: XFG 10-30,
  FZ50 10-45, XRG 10-45.
- **Clutch capacity = E+0x6C** (x displacement^(5/3) in LFS's own builds, so `size` raises it; power %
  and turbo don't). User test, XRG at ~790 Nm (2650 cc, 1.6 bar, 123%): clutch strength 50% and 100%
  slip, 300% no slip at all. Explains the earlier "no slip at 500 Nm" (that torque came from size).

## Tyre state (SOLVED 2026-12-19, burnout + whole-memory snapshots)

- Per wheel block (TYRE_BLOCKS E-0x1720 FL, -0x11E0 FR, -0xCA0 RL, -0x760 RR), from block+8:
  16 elements x 36 bytes: [x, v] x 3 (inner/middle/outer), c0, c1. x = tread thickness (m, ~9.5 mm
  new; burnout took the rears to 8.1 mm), v = surface heat, c = carcass heat.
- Temperature (K) = v / x / k, k per wheel (depends on the tyre: XRG front ~9800 vs rear ~11700).
  Calibrate k only with an evenly cold set: OutSim tyre air temps (OutSimWheel byte AirTemp) all
  equal, 2-20 s after spawn. Kept per model.
- **The physics state exists twice** (car object + a copy elsewhere on the heap, one step apart while
  driving): writes stick only when both are written. Copy found by approximate pattern match outside
  the car object (an exact match only works while parked; a careless match found the car's own next
  wheel block and the resulting write into engine data crashed LFS).
- **Copy search fixes (2026-12-19 late, user drove XRG at Westhill):** the search used to stop at
  the first front-left match, which was often a leftover car object of an earlier spawn (offset
  0x8a60000 = exactly the old engine object), so the hold only worked while paused. Now it skips all
  known car objects and accepts only a 4-wheel match. Under hard driving the two copies' heat values
  differ by >3%, so a copy that already matched is re-checked loosely (tread 2%, rest 25%) and kept per
  spawn. Result: user pushing hard, rears max 64.7 C at a 60 C target (was 86).
- Values near the wheel blocks that follow temperature but are rewritten every frame (derived):
  the per-wheel E-0x13D4 etc., several LFS.exe arrays (graph/scratch buffers).
- Verified: hold at 60 C shows 60/60/60 on F9 (AI XFG and the user's XRG after a cold calibration);
  no-wear keeps the tread.
- **Engine-size inertia SOLVED**: LFS adds per_kg x (engine mass added) to E+0x2C8 (+0x2CC = 100 x).
  Measured with LFS's own 1.5x builds: XFG 0.0979, XRG 0.0890, FBM 0.1336 per kg; other cars use
  0.449 x inertia / display mass (fits those three within ~5% of the change). verify_size on the XRG
  at 2700 cc: every physics field exact, incl. both inertia values.
- **Garage steering limit SOLVED (code)**: the garage builds the "Maximum Lock" slider (label via the
  runtime string slot for key 3a_maxlkval) with min 10 and max = call 0x7AB800D0(car). That function is
  hard-coded per car type (jump table on car id byte +0x1F8: returns 30, 45, ...; mods: max(15, mod byte)).
  Patching its first 6 bytes (55 8B EC 83 E4 F8) to B8 NN 00 00 00 C3 (mov eax, NN; ret) sets the limit
  for every car; the user confirmed the slider goes to 60 and the car steers further. Found by signature.

## All-cars verification (2026-12-19 night)

- Tyre temperature: calibrate k only in the first 2-8 s after spawn and only before lfstweak has
  written the tyres. The hold makes all elements evenly warm, which fooled the freshness check and
  gave each car a wrong k (road cars, start 30 C, showed ~90 on F9 for a 70 target; race cars,
  start 80 C, ~65). LFS pre-warms tyres per car: 30 (road), 40, 50, 65, 80 C (GTR/formula).
  After the fix: F9 69-71 C on all 20 cars at a 70 C target (test_tyreshots.py hold 70).
- Weight: stock vs +200 kg on all 20 cars: physics mass +200 exactly, tyre-load estimate +197..+221.
  Absolute tyre-load estimates read a few % high (downforce, load transfer), so only differences count.
- Engine sound copies: none for FBM, RAC, RB4 (their sound model doesn't keep a copy in this form).
  CORRECTED later: the user hears the RB4 sound change with cylinders/layout anyway (the engine
  object's own bytes drive it), so the page no longer says it can't; the search gives up after 3 tries. Search excludes only LFS.exe's range
  (heap can be above 0x70000000).
