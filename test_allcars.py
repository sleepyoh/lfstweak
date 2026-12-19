#!/usr/bin/env python3
"""Hands-off regression test: every setting on every car, with an AI driver.

For each car: set a profile that changes everything (from that car's stock values), spawn an AI in
it, wait, then check from memory and telemetry that each setting took effect. Resets the profile.
Needs the daemon (LFS launched by lfstweak) and LFS in single player. Writes test_results.md.

  test_allcars.py [CAR ...]     default: all known cars
"""
import json
import sys
import time
import urllib.request

from harness import rebuild
from lt import call

API = "http://127.0.0.1:8099/api/"
WAIT = 28  # s after spawn: tyre calibration happens 2-20 s in, turbo needs some driving


def api(name, body=None):
    req = urllib.request.Request(API + name, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


def profile_for(code, schema):
    s = {k: v["stock"] for k, v in schema.items()}
    turbo_stock = bool(s.get("turbo"))
    return {
        "size": round(s["size"] * 1.3), "power": 120, "revrange": 110, "rev": round(s["rev"] * 1.05),
        "turbo": 1, "boost": round((s["boost"] + 0.2) if turbo_stock else 0.8, 2),
        "clutch": 300, "noclutchheat": 1, "tyrehold": 1, "tyretemp": 70, "nowear": 1,
        "cyl": 4 if s["cyl"] == 6 else 6, "layout": 0 if s["layout"] == 2 else 2,
        "mass": round(s["mass"] + 100), "steeron": 1, "steer": 50,
    }


def low_speed_mass(secs):
    """Mass from tyre loads / (g + vertical accel), only below 45 km/h (no downforce to speak of)."""
    ps = json.loads(call("samples", str(secs), "speed,accel,wheels"))
    ms = []
    for p in ps:
        if p["wheels"] and 3 < p["speed"] < 45 and abs(p["accel"][2]) < 2 and all(w["touching"] for w in p["wheels"]):
            ms.append(sum(w["load"] for w in p["wheels"]) / (9.81 + p["accel"][2]))
    if len(ms) < 30:
        return None
    ms.sort()
    return ms[len(ms) // 2]


def carstate(code):
    for c in json.loads(call("carstate")):
        if c["code"] == code and c["ai"]:
            return c
    return None


def check(code):
    st = api("state")
    model = st["models"].get(code)
    if not model:
        return {"car": code, "error": "no stock values known (never seen)"}
    prof = profile_for(code, model["schema"])
    saved = st["profiles"].get(code)  # the user's own profile: put back afterwards
    api("reset", {"car": code})
    api("profile", {"car": code, "params": prof, "ai": True})
    t0 = time.time()
    rebuild(code)
    max_boost, max_heat, c = 0.0, 0.0, None
    while time.time() - t0 < WAIT:
        time.sleep(1)
        c = carstate(code)
        if c:
            max_boost = max(max_boost, c["live_boost"])
            max_heat = max(max_heat, c["clutch_heat"])
    r = {"car": code}
    if not c:
        r["error"] = "car not found / not mapped"
        return r
    want_cyl, want_lay = int(prof["cyl"]), int(prof["layout"])
    r["mapped"] = not c["bad"]
    r["values"] = bool(c["held"])
    # a car without sound-model copies (FBM) can't change its sound live: reported as n/a, not a failure
    r["sound"] = len(c["sound"]) == 0 or all(b == [want_cyl, want_lay] for b in c["sound_bytes"])
    r["sound_n"] = len(c["sound"])
    temps = c["tyre_temps"] or []
    r["tyre_cal"] = bool(c["tyre_k"]) and c["tyre_copy"] is not None
    r["tyre_temp"] = bool(temps) and all(abs(t - 70) <= 4 for t in temps)
    r["temps"] = [round(t) for t in temps]
    r["turbo"] = bool(c["flags"] & 1) and max_boost > 0.15
    r["boost"] = round(max_boost, 2)
    r["clutch_cool"] = max_heat < 0.3
    est = low_speed_mass(WAIT)
    want_phys = c["mass_live"]  # base + fuel: what the tyres actually carry
    # The physics mass field must hold the profile weight + driver. (Its effect on the physics was
    # checked as a difference, stock vs +200 kg, on every car: tyre-load estimates carry a few %
    # bias from downforce and load transfer, so absolute values aren't compared.)
    r["mass"] = abs(c["mass_base"] - (prof["mass"] + (c["driver"] or 0))) < 0.5
    r["mass_kg"] = f"{est:.0f}/{want_phys:.0f}" if est else "n/a (no slow samples)"
    restore(code, saved)
    return r


def restore(code, saved):
    api("reset", {"car": code})
    if saved:
        api("profile", {"car": code, "params": saved.get("params", {}), "ai": bool(saved.get("ai"))})
    else:
        api("profile", {"car": code, "ai": False})


def main():
    cars = [a.upper() for a in sys.argv[1:]] or sorted(api("state")["models"])
    cols = ["mapped", "values", "sound", "tyre_cal", "tyre_temp", "turbo", "clutch_cool", "mass"]
    rows = []
    for code in cars:
        try:
            r = check(code)
        except Exception as e:
            r = {"car": code, "error": repr(e)}
        rows.append(r)
        if "error" in r:
            print(f"{code}: ERROR {r['error']}", flush=True)
        else:
            bad = [k for k in cols if not r[k]]
            print(f"{code}: {'OK' if not bad else 'FAIL ' + ','.join(bad)}  temps {r['temps']} boost {r['boost']} "
                  f"mass {r['mass_kg']} sound copies {r['sound_n']}", flush=True)
    with open("test_results.md", "w") as f:
        f.write(f"# All-cars test {time.strftime('%Y-%m-%d %H:%M')}\n\n| car | " + " | ".join(cols)
                + " | tyre temps | boost | mass est/phys |\n|---|" + "---|" * (len(cols) + 3) + "\n")
        for r in rows:
            if "error" in r:
                f.write(f"| {r['car']} | ERROR: {r['error']} |\n")
                continue
            f.write(f"| {r['car']} | " + " | ".join("ok" if r[k] else "**FAIL**" for k in cols)
                    + f" | {r['temps']} | {r['boost']} | {r['mass_kg']} |\n")


if __name__ == "__main__":
    main()
