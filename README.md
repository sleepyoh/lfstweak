# lfstweak

Live memory tweaker for Live for Speed 0.8D, single player, on Linux (Wine/Proton via Blacksail).
Work in progress: see PLAN.md for status and next steps, NOTES.md for what's known about LFS memory.

## Use

Quit LFS first, then start the daemon. It launches LFS itself (Linux only lets a program edit
the memory of processes it started):

    python3 lfstweak.py daemon

Then, from another terminal:

    python3 lfstweak.py status          # is LFS attached?
    python3 lfstweak.py engines         # list engine objects of loaded cars
    python3 lfstweak.py eng 0 rev 9500  # rev limit of engine 0, live
    python3 lfstweak.py size 0 2600     # engine size of engine 0, live
    python3 lfstweak.py curve 60        # torque curve from the last 60 s of driving
    python3 lfstweak.py help            # everything else (memory scanner, dump, search)

`curve` and `tel` need OutSim enabled in LFS `cfg.txt`: `OutSim Mode 1`, `OutSim Port 30001`,
`OutSim Opts 1ff`.

## Files

- `lfstweak.py`: daemon core (launch, memory access, OutSim listener, freezing) and CLI client
- `cmds.py`: all commands; reloaded automatically when it changes, no LFS restart needed
- `lt.py`: helpers for scripting against the daemon
- `insim.py`: InSim protocol (packets for chat commands, camera, AI control and info)
- `compare.py`: print the demo cars' definition blocks side by side
- `verify_size.py`: hands-off check of `size` against LFS's own build, using an AI driver

The daemon starts LFS with InSim on port 29999. `python3 lfstweak.py insim` connects;
`say /sp`, `say /ai`, `view PLID`, `aic`, `aii` drive LFS from scripts (see `help`).
