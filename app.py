"""lfstweak app: car registry, profiles, the tick loop and the web API. Entry module of the daemon
(it calls handle, tick and http here); low-level commands fall through to cmds.py.

Registry: every engine object found in memory gets a record with its stock values. Records are
matched to cars on track by position (IS_MCI), which gives the PLID, model and you/AI. Mapped cars
get their model's profile applied (your car only, unless the profile says ai), recomputed from
stock every time, and re-applied when LFS rebuilds the car.
"""
import hashlib
import json
import math
import os
import struct
import time
import urllib.parse

import cmds
import insim
import tweaks as T

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
CURVES = os.path.join(HERE, "curves.json")
KNOWN = os.path.join(HERE, "known_cars.json")
SETTINGS = os.path.join(HERE, "settings.json")  # {"enabled": bool}: master switch for all tweaks  # stock values per model, so profiles are editable off track
SCAN_EVERY = 10.0      # s, background engine scan
SCAN_AFTER_EVENT = 1.5  # s after a car joins/resets/race starts
MCI_EVERY = 1.0
MAP_RADIUS = 5.0       # m, engine object position vs IS_MCI position
EVENTS = {"NPL", "RST", "PLL", "PLP", "TINY", 41, 58}  # 41 CRS car reset, 58 JRR

HELP = """app commands:
  cars                          cars found: engine object, PLID, model, you/AI, tweaks in effect
  set CAR PARAM VALUE           set a tweak in CAR's profile, applied live (PARAM: size rev idle mass)
  set CAR ai on|off             apply CAR's profile to AI drivers too (default: your car only)
  reset CAR [PARAM]             back to stock (the whole profile, or one param)
  profiles                      saved profiles
  size N CC                     one-off engine size on car N of 'cars' (tests; not saved)
  manual N clear                drop a one-off tweak, car N follows its profile again
  tweaks on|off                 master switch: off puts every car back to stock (profiles kept)
web UI: http://127.0.0.1:8099/

""" + cmds.HELP.replace("commands:\n", "", 1)


def reg_of(core):
    """App state in core.state (survives reloads); missing keys are added when the code grows."""
    reg = core.state.setdefault("reg", {})
    defaults = {"cars": dict, "last_scan": float, "scan_due": lambda: None, "last_mci": float,
                "insim_retry": float, "seq_seen": int, "outsim_seen": float, "changed": dict,
                "curves": load_curves, "curves_saved": time.time, "known": lambda: load_json(KNOWN),
                "settings": lambda: {"enabled": True, **load_json(SETTINGS)}}
    for k, make in defaults.items():
        if k not in reg:
            reg[k] = make()
    return reg


def stock_values(st):
    return {off: st[off] for off in T.F32_OFFSETS if off in st}


def tweak_key(tw):
    return hashlib.sha1(json.dumps(tw, sort_keys=True).encode()).hexdigest()[:10] if tw else "stock"


# ---------------------------------------------------------------- tick
def tick(core):
    reg = reg_of(core)
    now = time.time()
    try:
        m = core.attach()
    except Exception:
        reg["cars"].clear()
        return
    reg["_m"] = m
    reg["_players"] = core.state.get("is", {}).get("players", {})
    reg["_sta"] = core.state.get("is", {}).get("sta", {})
    profiles_cached(reg)
    try:
        garage_lock(reg, m)
    except Exception as ex:
        cmds.log_app("garage lock:", repr(ex))
    if not ensure_insim(core, reg, now):
        return
    st = cmds.pump(core)
    for d in st.get("log", []):
        if d.get("seq", 0) > reg["seq_seen"]:
            reg["seq_seen"] = d["seq"]
            if d["type"] in EVENTS:
                reg["scan_due"] = now + SCAN_AFTER_EVENT
    in_game = "GAME" in st.get("sta", {}).get("flag_names", [])
    if not in_game:
        return
    if (reg["scan_due"] and now >= reg["scan_due"]) or now - reg["last_scan"] > SCAN_EVERY:
        scan(core, reg, m)
    if now - reg["last_mci"] >= MCI_EVERY:
        reg["last_mci"] = now
        t0 = time.time()
        core.insim_send(insim.tiny("MCI", reqi=9))
        mci = cmds.wait_for(core, lambda s: s.get("mci") if s.get("mci", {}).get("t", 0) >= t0 else None, 0.3)
        if mci:
            map_cars(reg, m, mci["cars"], st.get("players", {}))
    apply_all(core, reg, m, st)
    record_curves(core, reg, st)


# The garage's steering-lock maximum is hard-coded per car in LFS.exe (a function returning 30, 45...).
# "Garage steering limit" replaces that function's first 6 bytes with `mov eax, N; ret`.
GARAGE_LOCK_SIG = bytes.fromhex("558bec83e4f883ec0cf681f401000004567419")


def player_car(reg):
    """Model of the player's own car (on track now, or the last one driven)."""
    for p in reg.get("_players", {}).values():
        if not p["ai"]:
            reg["last_player_car"] = p["car"]
            return p["car"]
    return reg.get("last_player_car")


def garage_lock(reg, m):
    """Garage steering-lock maximum from the player's car profile (Steering lock on + Max steering
    lock), LFS's own limits otherwise."""
    want = 0
    code = player_car(reg)
    prof = reg.get("profiles", {}).get(code, {}) if code else {}
    params = prof.get("params", {})
    if reg["settings"]["enabled"] and params.get("steeron") and params.get("steer"):
        want = max(10, min(60, int(params["steer"])))  # LFS caps the lock at 60 anyway
    addr = reg.get("garage_fn")
    if addr is None:
        if reg.get("garage_searched"):
            return
        reg["garage_searched"] = True  # once per LFS session (2 MB scan)
        tail = GARAGE_LOCK_SIG[6:]  # the first 6 bytes may already be patched: search on the rest
        for ra, rb, perms, path in m.regions(False, 0x70000000, 0x7c000000):
            if "x" not in perms:
                continue
            buf = m.read(ra, rb - ra) or b""
            i = buf.find(tail)
            while i != -1 and i >= 6:
                head = buf[i - 6:i]
                if head == GARAGE_LOCK_SIG[:6] or (head[0] == 0xB8 and head[2:6] == bytes([0, 0, 0, 0xC3])):
                    addr = reg["garage_fn"] = ra + i - 6
                    break
                i = buf.find(tail, i + 1)
            if addr is not None:
                break
        if addr is None:
            cmds.log_app("garage steering limit: function not found")
            return
    cur = m.read(addr, 6)
    ours = cur[0] == 0xB8 and cur[2:6] == bytes([0, 0, 0, 0xC3])
    if not (cur == GARAGE_LOCK_SIG[:6] or ours):
        cmds.log_app(f"garage steering limit: unknown bytes {cur.hex()} at {addr:#x}, not touching")
        return  # unknown bytes: don't touch
    target = bytes([0xB8, int(want), 0, 0, 0, 0xC3]) if want else GARAGE_LOCK_SIG[:6]
    if cur != target:
        m.write(addr, target)
        reg["garage_patched"] = bool(want)
        cmds.log_app(f"garage steering limit: {int(want)} deg" if want else "garage steering limit: LFS default")


def ensure_insim(core, reg, now):
    if core.insim:
        return True
    if now < reg["insim_retry"]:
        return False
    reg["insim_retry"] = now + 5
    try:
        core.insim_connect()
    except OSError:
        return False
    core.state["is"] = {}
    core.insim_send(insim.isi(reqi=1))
    for sub in ("SST", "NPL"):
        core.insim_send(insim.tiny(sub, reqi=2))
    cmds.log_app("InSim connected")
    return True


def scan(core, reg, m):
    reg["last_scan"] = time.time()
    reg["scan_due"] = None
    found = cmds.find_engines(m)
    cars = reg["cars"]
    for e in found:
        rec = cars.get(e)
        if rec:
            for off in T.F32_OFFSETS:  # offsets added to the model since this record was made
                if off not in rec["stock"]:
                    rec["stock"][off] = T.rf32(m, e + off)
            if "steer" not in rec["stock"] and not rec["applied"]:
                lock = m.read(e + T.STEER_LOCK, 1)[0]
                if 50 < T.rf32(m, e + T.SETUP_BRAKE) < 20000 and 5 <= lock <= 90:
                    rec["stock"]["steer"] = lock
            if "tyres_fresh" not in rec:
                rec["tyres_fresh"] = T.read_tyres(m, e)
            if rec["bad"] and not rec["applied"]:  # re-check with the current layout rules
                rec["bad"] = not T.check_layout(rec["stock"])
            if "flags" not in rec["stock"] and not rec["applied"]:
                rec["stock"]["flags"] = T.struct.unpack("<i", m.read(e + T.ENGINE_FLAGS, 4))[0]
            expect = rec.get("applied") or stock_values(rec["stock"])
            if T.matches(m, e, expect):
                continue
            cmds.log_app(f"engine object {e:08x} was rebuilt")
        stock = T.read_stock(m, e)
        cars[e] = {"e": e, "stock": stock, "bad": not T.check_layout(stock), "seen": time.time(),
                   "plid": None, "applied": None, "tweaks": {},
                   "tyres_fresh": T.read_tyres(m, e)}
    for e in list(cars):
        if e not in found:
            del cars[e]


def map_cars(reg, m, mci_cars, players=None):
    """Match engine objects to cars on track by position. Leftover objects of earlier cars can sit at
    the same spot, so: an object must have the stock engine its model is known to have, and when
    several qualify the newest object wins."""
    players = players or {}
    claims = {}
    for e, rec in sorted(reg["cars"].items(), key=lambda kv: kv[1]["seen"]):
        try:
            p = T.position(m, e)
        except Exception:
            rec["plid"] = None
            continue
        best = None
        for plid, c in mci_cars.items():
            pl = players.get(plid)
            known = known_stock(reg, pl["car"]) if pl else None
            if known and not T.same_model(rec["stock"], known):
                continue  # not this model's engine (e.g. a leftover object of another car)
            d = math.dist(p[:2], c["pos"][:2])
            if d < MAP_RADIUS and (best is None or d < best[0]):
                best = (d, plid)
        rec["plid"] = None
        if best:
            if best[1] in claims:  # a newer object claims the same car: it wins (records sorted by age)
                reg["cars"][claims[best[1]]]["plid"] = None
            claims[best[1]] = e
            rec["plid"] = best[1]


def wanted(rec, player, profiles, enabled=True):
    if "manual" in rec:
        return rec["manual"]
    if not enabled:
        return {}
    prof = profiles.get(player["car"], {})
    if player["ai"] and not prof.get("ai"):
        return {}
    return prof.get("params", {})


def apply_all(core, reg, m, st):
    profiles = profiles_cached(reg)
    players = st.get("players", {})
    for e, rec in reg["cars"].items():
        pl = players.get(rec["plid"]) if rec["plid"] else None
        if not pl or rec["bad"]:
            continue
        # Never write unless this is still the object we know: LFS can rebuild a car (even as another
        # model) at the same address, and then our stock values are wrong for it. Rescan first.
        expect = rec["applied"] or stock_values(rec["stock"])
        if (rec.get("code") and rec["code"] != pl["car"]) or not T.matches(m, e, expect):
            reg["scan_due"] = time.time()
            rec["plid"] = None
            continue
        if rec.get("spawn_plid") != rec["plid"]:
            # a new spawn (new PLID) on this object: recalibrate the tyres
            rec.update(spawn_plid=rec["plid"], seen=time.time(), tyres_fresh=T.read_tyres(m, e),
                       air=None, tyre_k=None, tyre_copy=None, tyre_copy_known=None,
                       tyre_written=False)
        if pl:
            rec.update(code=pl["car"], ai=pl["ai"], name=pl["name"])
            rec["stock"]["code"] = pl["car"]
            kn = known_stock(reg, pl["car"])
            if not rec["bad"] and (not kn or T.same_model(rec["stock"], kn)) \
                    and len(reg["known"].get(pl["car"], {})) != len(rec["stock"]):
                reg["known"][pl["car"]] = {str(k): v for k, v in rec["stock"].items()}
                save_json(KNOWN, reg["known"])
        want = T.clean(wanted(rec, pl, profiles, reg["settings"]["enabled"]), rec["stock"])
        if not want and rec["applied"] is None:
            continue
        values, info = T.compute(rec["stock"], want)
        same = rec["applied"] == values if want else rec["applied"] is None
        for off, v in T.live_holds(rec["stock"], want).items():
            if off == T.CLUTCH_HEAT:
                if T.rf32(m, e + off) <= T.CLUTCH_COOL_ABOVE:
                    continue
            elif T.holds_value(m, e, off, v):
                continue  # already there: writing would only trigger LFS's CRC message
            m.write(e + off, T.pack(v))
        # turbo switched off (stock turbo removed, or an added turbo taken away): LFS stops updating
        # the live boost and would keep using its last value, so zero it once
        was = (rec["applied"] or {}).get(T.ENGINE_FLAGS, ("i32", rec["stock"].get("flags", 0)))
        now = values.get(T.ENGINE_FLAGS, was)
        if was[1] & 1 and not now[1] & 1:
            for off in T.LIVE_BOOST:
                m.write(e + off, T.pack(0.0))
        # steering lock is only written while set; when the setting goes away, put stock back once
        if T.STEER_LOCK in (rec["applied"] or {}) and T.STEER_LOCK not in values and "steer" in rec["stock"]:
            m.write(e + T.STEER_LOCK, bytes([int(rec["stock"]["steer"])]))
        # engine values first: the tyre-copy and sound searches below scan memory and take seconds,
        # which used to delay the turbo etc. after every spawn
        if not (same and all(T.holds_value(m, e, off, v) for off, v in values.items())):
            T.write(m, e, values)
            if rec["tweaks"] != want:
                reg["changed"][rec["code"]] = time.time()
                cmds.log_app(f"{rec['code']} PLID {rec['plid']} ({'AI' if pl['ai'] else 'you'}): {want or 'stock'}")
            rec.update(applied=values if want else None, tweaks=want, info=info)
            write_sound(m, rec, values)
        elif want.get("cyl") is not None or want.get("layout") is not None:
            write_sound(m, rec, values) if not rec.get("sound") else None
        hold_tyres(m, rec, want, reg)


def find_tyre_copy(m, rec, reg=None):
    """LFS keeps the car's physics state twice; find the copy of the tyre elements elsewhere on the
    heap and return the address difference. The copies are one physics step apart while driving, so
    match approximately. Other car objects (leftovers of earlier spawns of the same model) look alike
    on one wheel, so skip them and accept only a candidate that matches all four wheels."""
    import numpy as np
    e = rec["e"]
    objs = [r["e"] for r in (reg or {}).get("cars", {}).values()] + [e]
    a = e + T.TYRE_BLOCKS[0] + 8
    ref = np.frombuffer(m.read(a, T.TYRE_LEN), "<f4").astype(np.float64)
    x0 = ref[0]
    for ra, rb, perms, path in m.regions(True):
        for cs in range(ra, rb, cmds.CHUNK):
            buf = m.read(cs, min(cmds.CHUNK, rb - cs))
            if not buf:
                continue
            arr = np.frombuffer(buf[:len(buf) // 4 * 4], "<f4")
            for i in np.nonzero(np.abs(arr - x0) < abs(x0) * 0.03)[0]:
                h = cs + 4 * int(i)
                if any(o - 0x8000 <= h < o + 0x8000 for o in objs) or 4 * i + T.TYRE_LEN > len(buf):
                    continue  # a car object (this one's other wheels, or another car's)
                cand = arr[i:i + T.TYRE_LEN // 4].astype(np.float64)
                if np.all(np.abs(cand - ref) <= np.abs(ref) * 0.03 + 1e-9) and tyre_copy_ok(m, e, a - h):
                    return a - h
    return None


def tyre_copy_ok(m, e, delta, loose=False):
    """Only write to a copy that matches the car's tyre state on all four wheels and lies outside the
    car object: a wrong offset would overwrite unrelated memory. Strict (3% on everything) to accept a
    new match. loose: re-checking an offset that already matched strictly. Under hard driving the heat
    values change fast between the two copies (and between our two reads), so then only the tread
    (slow) has to agree within 2% and the rest within 25%."""
    import numpy as np
    if delta is None or abs(delta) < 0x8000:
        return False
    tol = np.full(T.TYRE_LEN // 4, 0.03)
    if loose:
        tol[:] = 0.25
        for j in range(T.TYRE_ELEMS):
            tol[j * 9:j * 9 + 6:2] = 0.02  # tread thickness inner/middle/outer
    for blk in T.TYRE_BLOCKS:
        a = e + blk + 8
        x = np.frombuffer(m.read(a, T.TYRE_LEN), "<f4").astype(np.float64)
        b = m.read(a - delta, T.TYRE_LEN)
        if not b or len(b) < T.TYRE_LEN:
            return False
        y = np.frombuffer(b, "<f4").astype(np.float64)
        if not np.all(np.abs(x - y) <= np.abs(x) * tol + 1e-9):
            return False
    return True


def hold_tyres(m, rec, want, reg):
    temp = want.get("tyretemp", 80.0) if want.get("tyrehold") else None
    nowear = bool(want.get("nowear"))
    if temp is None and not nowear:
        return
    fresh = rec.get("tyres_fresh")
    if not fresh:
        return
    e = rec["e"]
    cur = T.read_tyres(m, e)
    if not cur:
        return
    ks = rec.get("tyre_k") or reg.get("tyre_k_model", {}).get(rec.get("code")) \
        or reg["settings"].get("tyre_k", {}).get(rec.get("code"))
    if not ks:
        return  # not calibrated yet (happens 2-20 s after the car spawns, while it's viewed)
    new = T.tyre_targets(cur, fresh, ks, temp, nowear)
    if not any(new):
        return
    delta = rec.get("tyre_copy")
    if delta is not None and abs(delta) < 0x8000:
        delta = None  # an old wrong match inside the car object
    if delta is None and rec.get("tyre_copy_known") and tyre_copy_ok(m, e, rec["tyre_copy_known"], loose=True):
        delta = rec["tyre_copy"] = rec["tyre_copy_known"]  # the copy this spawn already used
    if delta is None or not tyre_copy_ok(m, e, delta, loose=True):
        if time.time() < rec.get("tyre_retry", 0):
            return
        delta = rec["tyre_copy"] = find_tyre_copy(m, rec, reg)
        cmds.log_app(f"{rec.get('code')} tyre state copy at offset {delta:#x}" if delta else "tyre state copy not found")
        if delta is None or not tyre_copy_ok(m, e, delta):
            rec["tyre_copy"] = None
            rec["tyre_retry"] = time.time() + 5
            return
    rec["tyre_written"] = True
    rec["tyre_copy_known"] = delta
    for blk, nb in zip(T.TYRE_BLOCKS, new):
        if nb:
            m.write(e + blk + 8, nb)
            m.write(e + blk + 8 - delta, nb)


def write_sound(m, rec, values):
    """Cylinders/layout also go to the engine sound model's copies (found once per car object)."""
    if T.CYL not in values:
        return
    cyl, lay = values[T.CYL][1], values[T.LAYOUT][1]
    if not rec.get("sound"):
        if cyl == rec["stock"].get("cyl") and lay == rec["stock"].get("layout"):
            return  # nothing to change, don't search
        # some cars (FBM, RAC, RB4) have no separate sound copy: their sound follows the engine
        # object's own cylinder/layout bytes (user heard the RB4 change). Each search takes ~1 s,
        # so give up after a few tries instead of searching forever.
        if time.time() < rec.get("sound_retry", 0) or rec.get("sound_tries", 0) >= 3:
            return
        rec["sound_tries"] = rec.get("sound_tries", 0) + 1
        rec["sound"] = T.find_sound_copies(m, rec["e"], rec["stock"], cmds.find_bytes)
        if not rec["sound"]:
            rec["sound_retry"] = time.time() + 10
        cmds.log_app(f"{rec.get('code')} sound copies: {[hex(a) for a in rec['sound']]}")
    for a in rec["sound"]:
        if T.sound_ok(m, a, rec["stock"]):
            m.write(a, bytes([cyl, lay]))


def profiles_cached(reg):
    try:
        mt = os.path.getmtime(T.PROFILES)
    except FileNotFoundError:
        mt = 0
    if reg.get("profiles_mtime") != mt:
        reg["profiles"] = T.load_profiles()
        reg["profiles_mtime"] = mt
    return reg["profiles"]


# ---------------------------------------------------------------- torque curves per car + tweak set
def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def load_curves():
    return load_json(CURVES)


def known_stock(reg, code):
    k = reg["known"].get(code)
    return {(int(o) if o.lstrip("-").isdigit() else o): v for o, v in k.items()} if k else None


def capture_air(reg, st, pkts):
    """Calibrate the viewed car's tyres 2-20 s after its spawn, but only with a cold, even set (all
    four OutSim tyre air temperatures within 2 C): each wheel's heat values against its own air
    temperature. The result is kept per car model and reused when a spawn can't be calibrated (e.g.
    warm tyres after a pit stop)."""
    view = st.get("sta", {}).get("view_plid")
    rec = next((r for r in reg["cars"].values() if r["plid"] and r["plid"] == view), None)
    if not rec or rec.get("tyre_k") or not pkts:
        return
    age = time.time() - rec["seen"]
    if not 2 < age < 8 or pkts[-1][0] < rec["seen"] + 1.5:
        return
    if rec.get("tyre_written"):
        return  # our own hold has already changed these tyres (evenly!): they're no reference
    p = cmds.parse_outsim(pkts[-1][1])
    m = reg.get("_m")
    if not (p and p.get("wheels") and m):
        return
    airs_outsim = [w["air"] for w in p["wheels"]]
    if max(airs_outsim) - min(airs_outsim) > 2:
        return  # tyres not evenly cold: keep the model's earlier calibration
    tyres = T.read_tyres(m, rec["e"])
    if not tyres:
        return
    if not T.tyres_uniform(tyres):
        return  # not a fresh, even set (e.g. warm tyres kept through a pit stop): keep the old calibration
    reg.setdefault("tyre_k_air", {})
    airs = [0.0] * 4
    for i, b in enumerate(T.OUTSIM_TO_BLOCKS):
        airs[b] = float(airs_outsim[i])
    ks = T.tyre_calibrate(tyres, airs)
    rec.update(air=sum(airs) / 4, tyres_fresh=tyres, tyre_k=ks)
    if rec.get("code"):
        reg.setdefault("tyre_k_model", {})[rec["code"]] = ks
        reg["tyre_k_air"][rec["code"]] = max(airs_outsim)
        reg["settings"].setdefault("tyre_k", {})[rec["code"]] = ks  # kept across restarts
        save_json(SETTINGS, reg["settings"])
    cmds.log_app(f"{rec.get('code')} tyres calibrated at {airs} C: k {[round(k) for k in ks]}")


def core_track(reg):
    sta = reg.get("_sta") or {}
    return (sta.get("track"), sta.get("weather"))


def track_ambient(reg, pkts):
    """Ambient temperature = the lowest tyre air temperature (OutSim) seen for at least ~1 s in total
    (100 packets): tyres never get colder than the air, and single odd readings don't count."""
    track = core_track(reg)
    if reg.get("air_track") != track:  # ambient differs per track/weather: start over
        reg["air_track"] = track
        reg["air_hist"] = {}
        reg["ambient"] = None
    hist = reg.setdefault("air_hist", {})
    for t, d in pkts:
        p = cmds.parse_outsim(d)
        if p and p.get("wheels"):
            lo = min(w["air"] for w in p["wheels"])
            if 0 < lo < 60:
                hist[lo] = hist.get(lo, 0) + 1
    solid = [v for v, c in hist.items() if c >= 100]
    reg["ambient"] = float(min(solid)) if solid else None


def record_curves(core, reg, st):
    """Bin OutSim MaxTorqueAtVel by rpm for the viewed car, keyed by its model and tweak set."""
    view = st.get("sta", {}).get("view_plid")
    rec = next((r for r in reg["cars"].values() if r["plid"] and r["plid"] == view and "code" in r), None)
    last = reg["outsim_seen"]
    pkts = [(t, d) for t, d in list(core.outsim) if t > last]
    if pkts:
        reg["outsim_seen"] = pkts[-1][0]
        track_ambient(reg, pkts)
        capture_air(reg, st, pkts)
    if not rec or not pkts:
        return
    if time.time() - reg["changed"].get(rec["code"], 0) < 1.0:
        return  # let the change settle
    c = reg["curves"].setdefault(rec["code"], {}).setdefault(tweak_key(rec["tweaks"]),
                                                              {"tweaks": rec["tweaks"], "bins": {}})
    for t, d in pkts:
        p = cmds.parse_outsim(d)
        if not p or p["rpm"] < 500 or p["torque"] <= 0:
            continue
        b = c["bins"].setdefault(str(int(p["rpm"] // 100) * 100), [0.0, 0])
        b[0] += p["torque"]
        b[1] += 1
    if time.time() - reg["curves_saved"] > 30:
        reg["curves_saved"] = time.time()
        save_json(CURVES, reg["curves"])


def curve_points(c):
    return sorted((int(r), s / n) for r, (s, n) in c["bins"].items() if n >= 3)


# ---------------------------------------------------------------- commands
def sorted_cars(reg):
    return [reg["cars"][e] for e in sorted(reg["cars"])]


def find_stock(reg, code):
    rec = next((r for r in reg["cars"].values() if r.get("code") == code and not r["bad"]), None)
    return rec["stock"] if rec else known_stock(reg, code)


def set_profile(core, code, params=None, ai=None, reset=None):
    reg = reg_of(core)
    profiles = T.load_profiles()
    prof = profiles.setdefault(code, {"params": {}, "ai": False})
    if reset == "all":
        prof["params"] = {}
    elif reset:
        prof["params"].pop(reset, None)
    if params:
        merged = {**prof["params"], **params}
        st = find_stock(reg, code)
        prof["params"] = T.clean(merged, st) if st else {k: float(v) for k, v in merged.items()}
    if ai is not None:
        prof["ai"] = bool(ai)
    prof["updated"] = T.stamp()
    if not prof["params"] and not prof["ai"]:
        profiles.pop(code)
    T.save_profiles(profiles)
    reg["profiles_mtime"] = None
    return profiles.get(code, {"params": {}, "ai": False})


def cmd_cars(core, args):
    reg = reg_of(core)
    if not reg["cars"]:
        return "no cars found yet (in game? the scan runs every 10 s)"
    lines = ["#  engine    PLID  car   who  stock cc  tweaks"]
    for i, r in enumerate(sorted_cars(reg)):
        who = "-" if not r["plid"] else ("AI " if r.get("ai") else "you")
        tw = ", ".join(f"{k}={v:g}" for k, v in r["tweaks"].items()) or "stock"
        if "manual" in r:
            tw += " (one-off)"
        lines.append(f"{i:<2} {r['e']:08x}  {r['plid'] or '-':>4}  {r.get('code', '?'):<4}  {who:<3}  "
                     f"{r['stock'][T.DISP]:8.0f}  {'LAYOUT MISMATCH, not touched' if r['bad'] else tw}")
    return "\n".join(lines)


def cmd_set(core, args):
    code = args[0].upper()
    if args[1] == "ai":
        prof = set_profile(core, code, ai=args[2] in ("on", "1", "yes", "true"))
    else:
        if args[1] not in T.PARAMS:
            raise ValueError(f"unknown param {args[1]!r}; params: {', '.join(T.PARAMS)}")
        prof = set_profile(core, code, params={args[1]: float(args[2])})
    return f"{code}: {prof}"


def cmd_reset(core, args):
    code = args[0].upper()
    return f"{code}: {set_profile(core, code, reset=args[1] if len(args) > 1 else 'all')}"


def cmd_profiles(core, args):
    p = T.load_profiles()
    return json.dumps(p, indent=2) if p else "no profiles"


def cmd_size(core, args):
    reg = reg_of(core)
    tick(core)  # make sure the registry is fresh
    rec = sorted_cars(reg)[int(args[0])]
    if rec["bad"]:
        raise ValueError("layout mismatch on that engine object; not writing")
    cc = float(args[1])
    rec["manual"] = {} if abs(cc - rec["stock"][T.DISP]) < 0.01 else {"size": cc}
    values, info = T.compute(rec["stock"], rec["manual"])
    T.write(core.attach(), rec["e"], values)
    rec.update(applied=values if rec["manual"] else None, tweaks=rec["manual"], info=info)
    return (f"car {args[0]}: {rec['stock'][T.DISP]:.0f} -> {cc:.0f} cc\n"
            f"  est. peak {info['peak_torque']:.1f} Nm, {info['peak_power_kw']:.1f} kW; mass {info['mass']:.1f} kg")


def cmd_manual(core, args):
    rec = sorted_cars(reg_of(core))[int(args[0])]
    rec.pop("manual", None)
    return "ok"


def cmd_tweaks(core, args):
    reg = reg_of(core)
    if args:
        reg["settings"]["enabled"] = args[0] in ("on", "1", "yes", "true")
        save_json(SETTINGS, reg["settings"])
        tick(core)
    return "tweaks " + ("on" if reg["settings"]["enabled"] else "off (all cars stock)")


def cmd_tyrek(core, args):
    """tyrek CAR k_fl k_fr k_rl k_rr: set a model's tyre calibration (and use it on its cars now)."""
    reg = reg_of(core)
    code = args[0].upper()
    if code == "ALL" and len(args) > 1 and args[1] == "clear":
        reg["tyre_k_model"] = {}
        reg["tyre_k_air"] = {}
        reg["settings"]["tyre_k"] = {}
        save_json(SETTINGS, reg["settings"])
        for r in reg["cars"].values():
            r["tyre_k"] = None
        return "all tyre calibrations cleared"
    if len(args) > 1 and args[1] == "clear":
        reg.setdefault("tyre_k_model", {}).pop(code, None)
        for r in reg["cars"].values():
            if r.get("code") == code:
                r["tyre_k"] = None
        return f"{code} tyre calibration cleared: next cold spawn calibrates"
    ks = [float(a) for a in args[1:5]]
    reg.setdefault("tyre_k_model", {})[code] = ks
    reg.setdefault("tyre_k_air", {})[code] = reg.get("ambient") or 30.0
    reg["settings"].setdefault("tyre_k", {})[code] = ks
    save_json(SETTINGS, reg["settings"])
    for r in reg["cars"].values():
        if r.get("code") == code:
            r["tyre_k"] = ks
    return f"{code} tyre calibration {ks}"


def cmd_carstate(core, args):
    """carstate: JSON of the registry's internal per-car state (for tests)"""
    reg = reg_of(core)
    m = core.attach()
    out = []
    for r in sorted_cars(reg):
        if not r["plid"]:
            continue
        held = None
        if r.get("applied"):
            held = all(T.holds_value(m, r["e"], off, v) for off, v in r["applied"].items())
        temps = None
        ks = r.get("tyre_k") or reg.get("tyre_k_model", {}).get(r.get("code")) \
            or reg["settings"].get("tyre_k", {}).get(r.get("code"))
        if ks:
            cur = T.read_tyres(m, r["e"])
            temps = T.tyre_temps(cur, ks) if cur else None
        out.append({"e": r["e"], "plid": r["plid"], "code": r.get("code"), "ai": r.get("ai"), "bad": r["bad"],
                    "tweaks": r["tweaks"], "held": held, "sound": [hex(a) for a in r.get("sound", [])],
                    "sound_bytes": [list(m.read(a, 2)) for a in r.get("sound", [])],
                    "tyre_k": ks, "tyre_copy": r.get("tyre_copy"), "tyre_temps": temps,
                    "clutch_heat": T.rf32(m, r["e"] + T.CLUTCH_HEAT), "live_boost": T.rf32(m, r["e"] + T.LIVE_BOOST[0]),
                    "flags": struct.unpack("<i", m.read(r["e"] + T.ENGINE_FLAGS, 4))[0],
                    "mass_base": T.rf32(m, r["e"] + T.MASS_BASE[0]), "driver": T.driver_kg(r["stock"]),
                    "mass_live": T.rf32(m, r["e"] + T.MASS_LIVE),
                    "stock": {"disp": r["stock"][T.DISP], "mass": r["stock"][T.MASS_DISPLAY],
                              "turbo": T.is_turbo(r["stock"]), "boost0c": r["stock"].get(T.BOOST), "cyl": r["stock"].get("cyl"), "layout": r["stock"].get("layout")}})
    return json.dumps(out)


APP_CMDS = {"carstate": cmd_carstate, "tyrek": cmd_tyrek, "tweaks": cmd_tweaks, "cars": cmd_cars, "set": cmd_set, "reset": cmd_reset, "profiles": cmd_profiles,
            "size": cmd_size, "manual": cmd_manual}


def handle(core, argv):
    cmd = argv[0] if argv else "help"
    if cmd == "help":
        return HELP
    if cmd in APP_CMDS:
        return APP_CMDS[cmd](core, argv[1:])
    return cmds.handle(core, argv)


# ---------------------------------------------------------------- web API
def state_json(core):
    reg = reg_of(core)
    st = core.state.get("is", {})
    sta = st.get("sta", {})
    try:
        core.attach()
        lfs = True
    except Exception:
        lfs = False
    profiles = profiles_cached(reg)
    cars = []
    for i, r in enumerate(sorted_cars(reg)):
        if not r["plid"] and not r.get("code"):
            continue  # stale engine objects of cars no longer on track
        cars.append({
            "idx": i, "engine": f"{r['e']:08x}", "plid": r["plid"], "car": r.get("code"), "ai": r.get("ai"),
            "name": insim_text(r.get("name", "")), "bad": r["bad"], "on_track": bool(r["plid"]),
            "schema": T.schema(r["stock"]), "tweaks": r["tweaks"], "info": r.get("info"),
            "manual": "manual" in r, "stock_info": T.compute(r["stock"], {})[1],
            "sound_found": (len(r["sound"]) > 0) if "sound" in r else None,
        })
    tel = None
    if core.outsim:
        t, d = core.outsim[-1]
        p = cmds.parse_outsim(d)
        if p:
            tel = {k: p[k] for k in ("gear", "rpm", "speed", "throttle", "torque")}
            tel["age"] = time.time() - t
    return {
        "lfs": lfs, "insim": bool(core.insim),
        "game": {"track": sta.get("track"), "race": sta.get("race"), "view_plid": sta.get("view_plid"),
                 "in_game": "GAME" in sta.get("flag_names", []),
                 "version": st.get("ver", {}).get("version")},
        "players": [{"plid": p["plid"], "name": insim_text(p["name"]), "car": p["car"], "ai": p["ai"]}
                    for p in st.get("players", {}).values()],
        "cars": cars, "profiles": profiles, "params": list(T.PARAMS), "tel": tel,
        "enabled": reg["settings"]["enabled"], "ambient": reg.get("ambient"),
        "models": {code: model_json(reg, code, st, profiles)
                   for code in sorted(set(reg["known"]) | set(profiles)) if (st := find_stock(reg, code))},
    }


def measured_peaks(c):
    """Peak torque/power from a recorded curve (needs a reasonable rpm sweep)."""
    pts = curve_points(c) if c else []
    if len(pts) < 8:
        return None
    tq_rpm, tq = max(pts, key=lambda p: p[1])
    kw_rpm, kw = max(((r, t * (r + 50) / T.RADS_TO_RPM / 1000) for r, t in pts), key=lambda p: p[1])
    return {"peak_torque": tq, "peak_torque_rpm": tq_rpm + 50, "peak_power_kw": kw, "peak_power_rpm": kw_rpm + 50,
            "rpm_from": pts[0][0], "rpm_to": pts[-1][0] + 100}


def model_json(reg, code, st, profiles):
    want = T.clean(profiles.get(code, {}).get("params", {}), st) if reg["settings"]["enabled"] else {}
    curves = reg["curves"].get(code, {})
    return {"schema": T.schema(st), "stock_info": T.compute(st, {})[1], "info": T.compute(st, want)[1],
            "measured": {"now": measured_peaks(curves.get(tweak_key(want))),
                         "stock": measured_peaks(curves.get("stock"))}}


def insim_text(s):
    """Strip LFS colour codes (^0..^9, ^L etc.)."""
    out, i = [], 0
    while i < len(s):
        if s[i] == "^" and i + 1 < len(s):
            i += 2
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def curves_json(core, code):
    reg = reg_of(core)
    out = {}
    for key, c in reg["curves"].get(code, {}).items():
        pts = curve_points(c)
        if len(pts) >= 3:
            out[key] = {"tweaks": c["tweaks"], "points": pts}
    rec = next((r for r in reg["cars"].values() if r.get("code") == code and r["plid"]), None)
    return {"car": code, "curves": out, "current": tweak_key(rec["tweaks"]) if rec else None}


def http(core, method, path, body):
    url = urllib.parse.urlparse(path)
    q = dict(urllib.parse.parse_qsl(url.query))
    if url.path.startswith("/api/"):
        with core.lock:
            res = api(core, method, url.path[5:], q, json.loads(body) if body else {})
        return 200, "application/json", json.dumps(res).encode()
    name = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
    full = os.path.realpath(os.path.join(WEB, name))
    if not full.startswith(os.path.realpath(WEB) + os.sep) or not os.path.isfile(full):
        return 404, "text/plain", b"not found"
    ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
             ".svg": "image/svg+xml"}.get(os.path.splitext(full)[1], "application/octet-stream")
    with open(full, "rb") as f:
        return 200, ctype, f.read()


def api(core, method, name, q, data):
    if name == "state":
        return state_json(core)
    if name == "curves":
        return curves_json(core, q["car"])
    if method != "POST":
        return {"error": "use POST"}
    if name == "profile":
        prof = set_profile(core, data["car"], params=data.get("params"), ai=data.get("ai"))
        tick(core)
        return {"ok": True, "profile": prof}
    if name == "reset":
        prof = set_profile(core, data["car"], reset=data.get("param") or "all")
        tick(core)
        return {"ok": True, "profile": prof}
    if name == "enabled":
        reg = reg_of(core)
        reg["settings"]["enabled"] = bool(data["enabled"])
        save_json(SETTINGS, reg["settings"])
        tick(core)
        return {"ok": True, "enabled": reg["settings"]["enabled"]}
    if name == "say":
        return {"ok": True, "reply": cmds.handle(core, ["say", *data["text"].split()])}
    if name == "view":
        return {"ok": True, "reply": cmds.handle(core, ["view", str(data["plid"]), data.get("cam", "driver")])}
    if name == "clear_curve":
        reg_of(core)["curves"].get(data["car"], {}).pop(data["key"], None)
        return {"ok": True}
    return {"error": f"unknown api {name}"}
