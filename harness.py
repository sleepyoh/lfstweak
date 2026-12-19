"""Hands-off test helpers: drive LFS through InSim with an AI driver (see verify_size.py)."""
import re
import struct
import time

from lt import call, raw


def say(cmd, pause=1.0):
    out = call("say", *cmd.split())
    time.sleep(pause)
    return out


def racing():
    line = next(l for l in call("game", "0").splitlines() if l.startswith("track "))
    return "no race" not in line


def wait_until(pred, secs, what):
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return
        time.sleep(0.5)
    raise RuntimeError(f"timed out waiting for {what}")


def def_block(car):
    """Address of the car's definition block (name, then a plausible mass) in LFS.exe .data."""
    lines = call("maps").splitlines()
    data = None
    for i, l in enumerate(lines):
        if l.endswith("LFS.exe"):
            for l2 in lines[i + 1:]:
                if l2.split()[1].startswith("rw"):
                    data = [int(x, 16) for x in l2.split()[0].split("-")]
                    break
            break
    for h in call("bytes", (car.encode() + b"\0").hex()).splitlines()[1:]:
        a = int(h.split()[0], 16)
        if data[0] <= a < data[1] and 100 < struct.unpack("<f", raw(a + 4, 4))[0] < 3000:
            return a
    raise RuntimeError(f"no definition block for {car} (load it once first)")


def rebuild(car, track="BL1"):
    """New race with one AI in a freshly loaded car. Returns its PLID."""
    if racing():
        say("/end")
        wait_until(lambda: not racing(), 15, "race setup screen")
    if track:
        say(f"/track {track}", 3)
    say("/clear")
    other = "XRG" if car != "XRG" else "XFG"
    say(f"/car {other}")
    say(f"/car {car}")
    say("/ai", 3)
    for _ in range(6):
        if "DIALOG" in call("game", "0"):
            call("key", "esc")  # a stray LFS dialog (e.g. chat entry) blocks /ready
            time.sleep(1)
        say("/ready", 5)  # starts the race from the single player setup screen
        if racing():
            break
    else:
        raise RuntimeError("race did not start")
    plid = int(re.search(r"PLID (\d+)", call("players")).group(1))
    call("view", plid, "driver")
    return plid


def live_engine(plid):
    """Index of the engine object that's actually running (its E+0x40 moves while driving)."""
    for _ in range(60):
        if float(call("aii", plid).split("speed")[1].split()[0]) > 30:
            break
        time.sleep(1)
    rows = [l.split() for l in call("engines").splitlines()[1:]]
    addrs = [int(r[1], 16) for r in rows]
    first = [raw(a + 0x40, 4) for a in addrs]
    for _ in range(20):
        time.sleep(0.25)
        moving = [i for i, a in enumerate(addrs) if raw(a + 0x40, 4) != first[i]]
        if len(moving) == 1:
            return moving[0], addrs[moving[0]]
    raise RuntimeError(f"can't tell which engine is live: {[hex(a) for a in addrs]}")


def current_plid():
    return int(re.search(r"PLID (\d+)", call("players")).group(1))


def f32(addr):
    return struct.unpack("<f", raw(addr, 4))[0]
