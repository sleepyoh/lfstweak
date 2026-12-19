#!/usr/bin/env python3
"""Check `size` against LFS's own engine build, hands-off (InSim + an AI driver).

Runs, on the current track, with an AI driver in the demo car (default XFG):
  1. stock car
  2. LFS's own build at the target displacement (definition block edited, car reloaded)
  3. stock again, then `size` to the target displacement live
and compares every engine/mass field and the OutSim torque curve of 2 against 3.

Needs the daemon running (it launches LFS with InSim), InSim connected (`lfstweak.py insim`)
and LFS in single player (`lfstweak.py say /sp`).

  verify_size.py [CC] [CAR] [SECS]      defaults: 1950 XFG 45
"""
import re
import struct
import sys
import time

from lt import call, raw

FIELD_OFFS = list(range(-0x10, 0x74, 4)) + list(range(0x270, 0x2D4, 4))
DEF_DISP = 0x20  # displacement in the car definition block, from the name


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


def rebuild(car):
    """New race with one AI in a freshly loaded car. Returns its PLID."""
    if racing():
        say("/end")
        wait_until(lambda: not racing(), 15, "race setup screen")
    say("/clear")
    other = "XRG" if car != "XRG" else "XFG"
    say(f"/car {other}")
    say(f"/car {car}")
    say("/ai", 3)
    for _ in range(6):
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


def fields(addr):
    """f32 at every offset, plus which ones change on their own (live state)."""
    a = {o: struct.unpack("<f", raw(addr + o, 4))[0] for o in FIELD_OFFS}
    time.sleep(0.5)
    b = {o: struct.unpack("<f", raw(addr + o, 4))[0] for o in FIELD_OFFS}
    return a, {o for o in FIELD_OFFS if a[o] != b[o]}


def curve(secs):
    time.sleep(secs)
    out = {}
    for l in call("curve", secs).splitlines()[1:-1]:
        rpm, tq = l.split()[:2]
        out[int(rpm)] = float(tq)
    return out


def run(label, car, secs, setup=None):
    plid = rebuild(car)
    idx, addr = live_engine(plid)
    if setup:
        print("  ", call("size", idx, setup).replace("\n", "\n   "))
    f, drift = fields(addr)
    print(f"{label}: PLID {plid}, engine {idx} at {addr:08x}, disp {f[0x04]:.1f} cc; recording {secs}s")
    return f, drift, curve(secs)


def main():
    cc = float(sys.argv[1]) if len(sys.argv) > 1 else 1950
    car = sys.argv[2] if len(sys.argv) > 2 else "XFG"
    secs = float(sys.argv[3]) if len(sys.argv) > 3 else 45
    print(call("insim").splitlines()[-1])

    stock = run("stock", car, secs)
    blk = def_block(car)
    disp0 = struct.unpack("<f", raw(blk + DEF_DISP, 4))[0]
    print(f"definition block {blk:08x}: {disp0:.1f} cc")
    try:
        call("write", hex(blk + DEF_DISP), "f32", cc)
        lfs = run(f"LFS {cc:.0f} cc build", car, secs)
    finally:
        call("write", hex(blk + DEF_DISP), "f32", disp0)
    live = run(f"live size {cc:.0f} cc", car, secs, setup=cc)
    idx, addr = live_engine(int(re.search(r"PLID (\d+)", call("players")).group(1)))
    call("size", idx, disp0)  # back to stock

    drift = stock[1] | lfs[1] | live[1]
    print("\nfield     stock         LFS build     live size     error")
    worst = 0
    for o in FIELD_OFFS:
        s, l, v = stock[0][o], lfs[0][o], live[0][o]
        if o in drift:
            continue
        if s == l == v:
            continue
        err = (v - l) / l if l else float("inf") if v else 0
        worst = max(worst, abs(err))
        mark = "" if abs(err) < 0.001 else "  <--"
        print(f"{o:+#06x}  {s:12.6g}  {l:12.6g}  {v:12.6g}  {err:+9.4%}{mark}")
    print(f"(skipped live-state offsets: {', '.join(f'{o:+#x}' for o in sorted(drift))})")
    print(f"worst field error: {worst:.4%}")

    print("\n   rpm   stock   LFS build   live size   diff")
    for r in sorted(set(lfs[2]) & set(live[2])):
        print(f"{r:>6}  {stock[2].get(r, float('nan')):6.1f}  {lfs[2][r]:9.1f}   {live[2][r]:9.1f}  "
              f"{(live[2][r] - lfs[2][r]) / lfs[2][r]:+7.2%}")


if __name__ == "__main__":
    main()
