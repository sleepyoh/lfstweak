#!/usr/bin/env python3
"""Screenshot the F9 tyre temperatures of every car, to compare what LFS shows with lfstweak.

  test_tyreshots.py spawn [CAR ...]   stock car, 3 s after spawn: F9 vs OutSim tyre air temperature
  test_tyreshots.py hold T [CAR ...]  tyre hold at T C, 18 s after spawn: F9 vs the target

Saves one cropped F9 image per car and a labelled grid (tyreshots_<mode>.png) next to this file.
"""
import json
import os
import subprocess
import sys
import time

from PIL import Image, ImageDraw

from harness import rebuild
from lt import call
from test_allcars import api, carstate, restore

HERE = os.path.dirname(os.path.abspath(__file__))
SHOTS = os.path.join(HERE, "tyreshots")


def lfs_window():
    ids = subprocess.run(["xprop", "-root", "_NET_CLIENT_LIST"], capture_output=True, text=True,
                         env={**os.environ, "DISPLAY": ":0"}).stdout
    for w in [x.strip(",") for x in ids.split() if x.startswith("0x")]:
        name = subprocess.run(["xprop", "-id", w, "WM_NAME"], capture_output=True, text=True,
                              env={**os.environ, "DISPLAY": ":0"}).stdout
        if "Live for Speed" in name:
            return w
    raise RuntimeError("LFS window not found")


def grab(path):
    w = lfs_window()
    env = {**os.environ, "DISPLAY": ":0"}
    tmp = path + ".full.png"
    for _ in range(3):  # the first capture after a pause can be a stale frame
        subprocess.run(["import", "-window", w, tmp], env=env, check=True, timeout=20)
        time.sleep(0.8)
    im = Image.open(tmp)
    W, H = im.size
    # F9 tyre panels: bottom-left and bottom-right corners
    left = im.crop((0, int(H * 0.80), int(W * 0.14), H))
    right = im.crop((int(W * 0.86), int(H * 0.80), W, H))
    out = Image.new("RGB", (left.width + right.width + 10, left.height), "black")
    out.paste(left, (0, 0))
    out.paste(right, (left.width + 10, 0))
    out.save(path)
    os.remove(tmp)
    return out


def main():
    mode = sys.argv[1]
    target = float(sys.argv[2]) if mode == "hold" else None
    cars = [a.upper() for a in sys.argv[3 if mode == "hold" else 2:]] or sorted(api("state")["models"])
    os.makedirs(SHOTS, exist_ok=True)
    tiles, info = [], {}
    saved_all = api("state")["profiles"]
    for code in cars:
        api("reset", {"car": code})
        params = {"tyrehold": 1, "tyretemp": target} if mode == "hold" else {}
        api("profile", {"car": code, "params": params, "ai": True})
        rebuild(code)
        time.sleep(3 if mode == "spawn" else 18)
        ps = json.loads(call("samples", "0.5", "wheels"))
        air = [w["air"] for w in ps[-1]["wheels"]] if ps and ps[-1]["wheels"] else None
        c = carstate(code) or {}
        img = grab(os.path.join(SHOTS, f"{mode}_{code}.png"))
        calc = [round(t) for t in (c.get("tyre_temps") or [])]
        info[code] = {"air_RL_RR_FL_FR": air, "lfstweak_FL_FR_RL_RR": calc}
        tiles.append((code, img, f"air {air}  calc {calc}"))
        print(code, info[code], flush=True)
        restore(code, saved_all.get(code))
    # grid: 2 columns, label above each tile
    tw = max(t[1].width for t in tiles)
    th = max(t[1].height for t in tiles) + 22
    cols = 2
    rows = (len(tiles) + cols - 1) // cols
    grid = Image.new("RGB", (cols * (tw + 10), rows * th), "white")
    d = ImageDraw.Draw(grid)
    for i, (code, img, label) in enumerate(tiles):
        x, y = (i % cols) * (tw + 10), (i // cols) * th
        d.text((x + 4, y + 4), f"{code}  {label}", fill="black")
        grid.paste(img, (x, y + 20))
    out = os.path.join(HERE, f"tyreshots_{mode}.png")
    grid.save(out)
    with open(os.path.join(SHOTS, f"{mode}.json"), "w") as f:
        json.dump(info, f, indent=1)
    print("grid:", out)


if __name__ == "__main__":
    main()
