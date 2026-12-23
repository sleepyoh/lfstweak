# lfstweak

Live memory tweaker for Live for Speed 0.8D, single player, on Linux (Wine/Proton).
Only for single player: don't go online with it. Work in progress.

## Setup

Needs Python 3 and `numpy` (`test_tyreshots.py` also needs Pillow, ImageMagick and `xprop`).

Set `LFSTWEAK_LAUNCH` to the command that starts LFS on your system. lfstweak adds
`/insim=29999` at the end. For example, with plain Wine or umu-launcher:

    export LFSTWEAK_LAUNCH="env WINEPREFIX=$HOME/.wine wine $HOME/LFS/LFS.exe"
    export LFSTWEAK_LAUNCH="env WINEPREFIX=$HOME/Games/lfs umu-run $HOME/LFS/LFS.exe"

The default is `blacksail run Lfs LFS --`, my own prefix manager. I've only tested that one, which
runs LFS with umu-launcher and GE-Proton.

For an app menu entry, put the real path in `lfstweak.desktop` (and `env LFSTWEAK_LAUNCH="..."`
before `python3` if you need it), then copy it to `~/.local/share/applications/`.

## Use

Quit LFS first (lfstweak has to start LFS itself: Linux only lets a program edit the memory of
processes it started). Then pick **lfstweak** in the app menu (if you added it), or run:

    python3 lfstweak.py start

It starts LFS (with InSim), and opens the tweak page at http://127.0.0.1:8099/. Quitting LFS
stops lfstweak too.

On the page: pick a car on the left (cars on track, or saved profiles), move the sliders. Changes
apply live and are saved per car model (`profiles.json`); they're re-applied automatically
whenever LFS rebuilds the car (new race, rejoining, restarting LFS). By default a profile only
affects your own car; tick "Also apply to AI drivers" to give AI cars of that model the same tweaks.
The **Tweaks on/off** switch at the top puts every car back to stock (profiles kept), for quick
before/after comparisons.

| Setting | What it does | Verified |
|---|---|---|
| Engine size | everything LFS changes when it builds a bigger/smaller engine: torque, friction, rev character, engine mass | fields exact vs LFS's own build, torque curve within 0.1% |
| Rev limit | where the limiter cuts in | on track |
| Idle | idle speed | live, parked car |
| Power | whole torque curve x % (rpm character kept) | curve x exactly % |
| Cam (power band) | moves peak power to higher or lower rpm, like a cam change | torque peak rpm x r^0.57 measured |
| Turbo | fit a turbo to any car, or remove a stock one | live boost and engine torque (XRT 318 -> 149 Nm off) |
| Turbo boost | boost pressure, whenever the car has a turbo | live boost and engine torque |
| Clutch strength | torque the clutch holds (raise it with big power or turbo) | on track: XRG ~790 Nm slips at 50/100%, none at 300% |
| Clutch never overheats | keeps the clutch cool (a hot clutch slips: the F9 "CT" bar) | clutch temperature held at 0 |
| Hold tyre temperature | keeps all four tyres at the temperature you pick (calibrates on cold tyres after spawn: sit still ~5 s) | F9 shows the set temperature |
| No tyre wear | tread never wears down | tread thickness held |
| Garage steering limit (left panel) | raises the garage's Maximum Lock range for every car, up to 60 deg, LFS's own hard cap (LFS hard-codes 30-45 per car; lfstweak patches that one function, off restores it) | garage goes to 60, car steers further |
| Steering lock | max steering angle, 5-90 deg, beyond the garage limit | FOX 20 -> 55 deg at the wheels (OutSim), live |
| Cylinders / Engine layout | 1-16 cylinders, inline / flat / V: changes the engine sound | listened: 1-cyl, V6 and flat-4 all audibly different |
| Weight | car mass the physics uses (driver excluded, as LFS shows it) | tyre loads in telemetry |

The torque/power chart is measured from LFS telemetry while you drive (or while the camera is in
cockpit view on another car), so stock and tweaked curves fill in as the engine sweeps the rev range.

Command line (daemon running):

    python3 lfstweak.py cars                # cars found, who drives them, tweaks in effect
    python3 lfstweak.py set XFG size 2600   # same as the slider (saved in the profile)
    python3 lfstweak.py reset XFG           # back to stock
    python3 lfstweak.py help                # everything else (scanner, InSim, telemetry)

`curve`, `mass` and the chart need OutSim on in LFS `cfg.txt`: `OutSim Mode 1`, `OutSim Port 30001`,
`OutSim Opts 1ff`.

## Files

- `lfstweak.py`: daemon core (launch, memory access, OutSim, InSim link, web server) and CLI client
- `app.py`: car registry, profiles, the tick loop, web API (hot-reloaded)
- `tweaks.py`: the tweak model: offsets and how each setting is computed from stock (hot-reloaded)
- `cmds.py`: low-level commands: scanner, telemetry, InSim commands (hot-reloaded)
- `web/index.html`: the tweak page
- `harness.py`: hands-off test helpers (AI driver races via InSim)
- `lt.py`: helpers for scripting against the daemon
- `insim.py`: InSim protocol (packets for chat commands, camera, AI control and info)
- `compare.py`: print the demo cars' definition blocks side by side
- `verify_size.py`: hands-off check of `size` against LFS's own build, using an AI driver
- `test_allcars.py`: every setting on every car with an AI driver (writes test_results.md)
- `test_tyreshots.py`: F9 tyre temperature screenshots of every car (spawn / hold)

The daemon starts LFS with InSim on port 29999. `python3 lfstweak.py insim` connects;
`say /sp`, `say /ai`, `view PLID`, `aic`, `aii` drive LFS from scripts (see `help`).

## License

Apache License 2.0, see [LICENSE](LICENSE). Not affiliated with Live for Speed.
