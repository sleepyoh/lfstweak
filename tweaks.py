"""Tweak model: what can be changed on a car, and how, always computed from the car's stock values.

A car on track has a heap "car object"; E is the address of its engine block inside it, found by
signature (cmds.find_engines). All offsets below are from E and were verified on LFS 0.8D
(NOTES.md). Applying tweaks = computing every value from stock and writing them, so applying the
same tweaks twice is harmless and applying {} restores stock.
"""
import json
import math
import os
import struct
import time

RADS_TO_RPM = 30 / math.pi
HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES = os.path.join(HERE, "profiles.json")

# ---------------------------------------------------------------- offsets from E
IDLE, SIG, DISP, CYL, LAYOUT, TORQUE_PER_CC, REV = -0x04, 0x00, 0x04, 0x08, 0x09, 0x18, 0x24
POS = -0x140             # 3 x i32, 1 m = 65536: car position (matches IS_MCI)
MASS_DISPLAY = 0x29C     # total mass as LFS shows it (no driver); not read by the physics
MASS_BASE = (-0x1970, -0x19B8)  # physics mass = display mass + driver; -0x1970 drives the live mass
MASS_LIVE = -0x1CD8      # base + fuel, recomputed by LFS every frame (read only)
DRIVER_KG = 70.0

# What LFS changes when it builds an engine with displacement x k: offset -> exponent of k
# (XFG 1.3 vs LFS's 2.6 L and 1.95 L builds: exact)
SIZE_RULES = {-0x0C: 2, -0x08: 5 / 3, 0x44: 1, 0x4C: -1 / 3, 0x50: -1 / 3, 0x6C: 5 / 3}
# Peak power/torque summaries: power-law fits to the k = 2 build (within ~0.3% at k = 1.5)
SUMMARY_RULES = {
    0x5C: math.log2(126595 / 85603),   # peak power W
    0x60: math.log2(562.9 / 736.3),    # peak power rad/s
    0x64: math.log2(249.61 / 129.66),  # peak torque Nm
    0x68: math.log2(435.2 / 569.4),    # peak torque rad/s
}
PEAK_TORQUE_X4 = 0x34
BOOST, PRESSURE = 0x0C, 0x10  # turbo cars: boost target (bar) and 1 + boost; live boost follows BOOST
ENGINE_FLAGS = -0x14          # i32; bit 0 = turbo (13 on turbo cars, 12 on NA)
TURBO_CONSTS = (0x54, 0x58)  # turbo-only constants (0 on NA cars); +0x98 is the LIVE turbo speed, never write it
RB4_TURBO = {0x54: 0.03494, 0x58: 1.853e-6}  # used when an NA car gets a turbo
LIVE_BOOST = (0x9C, 0xA0, 0xA4)    # live boost (bar); freezes when the turbo is switched off: zero it
DEFAULT_BOOST = 0.75
SETUP = -0x1AE8               # the car's live setup (same layout as a .set file, 132 bytes)
STEER_LOCK = SETUP + 0x18     # u8 degrees, read live by the steering (garage max is per car; 90 works)
SETUP_BRAKE = SETUP + 0x10    # f32 brake strength (layout check)
# Tyres: per wheel 16 elements of 36 bytes from block + 8: [x, v] x 3 (inner/middle/outer), c0, c1
# x = tread thickness (m), v = surface heat, c = carcass heat; temperature ~ v / x / const.
# LFS keeps the physics state twice (car object + a copy elsewhere): both must be written.
TYRE_BLOCKS = (-0x1720, -0x11E0, -0xCA0, -0x760)
TYRE_ELEMS, TYRE_ELEM = 16, 36
TYRE_LEN = TYRE_ELEMS * TYRE_ELEM
CLUTCH_CAP = 0x6C            # clutch torque capacity (x displacement^(5/3) in LFS's own builds); verified on track
CLUTCH_COOL_ABOVE = 0.25     # reset clutch temperature only above this (each external write = "CRC CHANGED")
CLUTCH_HEAT = 0x74            # live clutch temperature, 0 = cool, 1 = red (F9 display "CT")
POWER_SCALED = (0x44, -0x0C, -0x08, 0x5C, 0x64, PEAK_TORQUE_X4)  # x power factor: verified, curve x1.500 at every rpm
MASS_PARTS = (0x27C, 0x280, 0x298)  # engine mass parts, each x k
INERTIA = 0x2C8      # inertia LFS raises with engine mass (+0x2CC = 100 x it)
INERTIA_X100 = 0x2CC
# inertia added per kg of engine mass in LFS's own builds (demo cars, 1.5x displacement); other cars
# use INERTIA_RULE x inertia / mass, which fits these three within ~5%
INERTIA_PER_KG = {"XFG": 0.0979219, "XRG": 0.0889645, "FBM": 0.133648}
INERTIA_RULE = 0.449

F32_OFFSETS = sorted({IDLE, DISP, BOOST, PRESSURE, *TURBO_CONSTS, TORQUE_PER_CC, REV, *SIZE_RULES, *SUMMARY_RULES, PEAK_TORQUE_X4,
                      *MASS_PARTS, MASS_DISPLAY, *MASS_BASE, INERTIA, INERTIA_X100})


def rf32(m, addr):
    return struct.unpack("<f", m.read(addr, 4))[0]


def read_stock(m, e):
    st = {off: rf32(m, e + off) for off in F32_OFFSETS}
    b = m.read(e + CYL, 2)
    st["cyl"], st["layout"] = b[0], b[1]
    st["flags"] = struct.unpack("<i", m.read(e + ENGINE_FLAGS, 4))[0]
    brake = rf32(m, e + SETUP_BRAKE)
    lock = m.read(e + STEER_LOCK, 1)[0]
    if 50 < brake < 20000 and 5 <= lock <= 90:
        st["steer"] = lock
    return st


def check_layout(st):
    """True if these stock values look like an engine + car object as we know it."""
    return (abs(st[PEAK_TORQUE_X4] - 4 * st[0x64]) < 0.01 * st[0x64]
            and abs(st[0x44] - st[TORQUE_PER_CC] * st[DISP]) < 0.01 * st[0x44]
            and 0 < st[0x60] < 3000 and 0 < st[0x68] < 3000
            and 100 < st[MASS_DISPLAY] < 5000
            and all(0 < st[p] < st[MASS_DISPLAY] for p in MASS_PARTS)
            and driver_kg(st) is not None)


def driver_kg(st):
    """Physics mass minus display mass: 70 on AI cars, 0 on the player's own car (driver counted
    elsewhere). None if it's neither (unknown layout)."""
    d = st[MASS_BASE[0]] - st[MASS_DISPLAY]
    if abs(st[MASS_BASE[1]] - st[MASS_BASE[0]]) > 0.5:
        return None
    for kg in (DRIVER_KG, 0.0):
        if abs(d - kg) < 0.5:
            return kg
    return None


# ---------------------------------------------------------------- parameters
# key: (label, unit, stock value from stock dict, min, max, step)
PARAMS = {
    "cyl": {"label": "Cylinders", "hint": "engine sound", "unit": "", "step": 1,
            "stock": lambda st: float(st.get("cyl", 4)), "min": lambda s: 1, "max": lambda s: 16},
    "layout": {"label": "Engine layout", "kind": "choice", "hint": "engine sound",
               "options": {0: "Inline", 1: "Flat", 2: "V"}, "stock": lambda st: float(st.get("layout", 0))},
    "size": {"label": "Engine size", "unit": "cc", "step": 10,
             "stock": lambda st: st[DISP], "min": lambda s: max(50, s * 0.25), "max": lambda s: min(12000, s * 4)},
    "rev": {"label": "Rev limit", "unit": "rpm", "step": 50,
            "stock": lambda st: st[REV] * RADS_TO_RPM, "min": lambda s: s * 0.5, "max": lambda s: min(25000, s * 2)},
    "idle": {"label": "Idle", "unit": "rpm", "step": 50,
             "stock": lambda st: st[IDLE] * RADS_TO_RPM, "min": lambda s: 400, "max": lambda s: 3000},
    "power": {"label": "Power", "unit": "%", "step": 1,
              "stock": lambda st: 100.0, "min": lambda s: 25, "max": lambda s: 400},
    "revrange": {"label": "Cam (power band)", "hint": "moves peak power to higher or lower rpm", "unit": "%", "step": 1,
                 "stock": lambda st: 100.0, "min": lambda s: 60, "max": lambda s: 180},
    "turbo": {"label": "Turbo", "kind": "toggle", "hint": "fit or remove a turbo",
              "stock": lambda st: 1.0 if is_turbo(st) else 0.0},
    "boost": {"label": "Turbo boost", "unit": "bar", "step": 0.05, "digits": 2, "needs": "turbo",
              "stock": lambda st: st[BOOST] if is_turbo(st) else DEFAULT_BOOST,
              "min": lambda s: 0.0, "max": lambda s: 3.0},
    "clutch": {"label": "Clutch strength", "hint": "torque the clutch holds before slipping; raise it for big power", "unit": "%", "step": 5,
               "stock": lambda st: 100.0, "min": lambda s: 50, "max": lambda s: 1000},
    "noclutchheat": {"label": "Clutch never overheats", "kind": "toggle",
                     "hint": "a hot clutch slips; this keeps it cool", "stock": lambda st: 0.0},
    "tyrehold": {"label": "Hold tyre temperature", "kind": "toggle",
                 "hint": "keep all four tyres at the temperature below", "stock": lambda st: 0.0},
    "tyretemp": {"label": "Tyre temperature", "unit": "°C", "step": 1, "needs": "tyrehold",
                 "stock": lambda st: 80.0, "min": lambda s: 10, "max": lambda s: 200},
    "nowear": {"label": "No tyre wear", "kind": "toggle", "hint": "tread never wears down", "stock": lambda st: 0.0},
    "steeron": {"label": "Steering lock", "kind": "toggle",
                "hint": "raise the max lock you can pick in the garage; off = LFS limits", "stock": lambda st: 0.0},
    "steer": {"label": "Max steering lock", "needs": "steeron", "unit": "°", "step": 1,
              "hint": "the garage steering page goes up to this; pick your lock there",
              "stock": lambda st: 45.0, "min": lambda s: 10, "max": lambda s: 60,  # LFS caps the lock at 60
              "unknown": lambda st: True},
    "mass": {"label": "Weight", "unit": "kg", "step": 5,
             "stock": lambda st: st[MASS_DISPLAY], "min": lambda s: s * 0.3, "max": lambda s: s * 3},
}


def is_turbo(st):
    """Stock turbo car? Engine flags bit 0; older records without flags: boost/pressure pattern
    (turbo cars carry boost at +0x0C and 1 + boost at +0x10, e.g. XRT 0.85/1.85)."""
    if "flags" in st:
        return bool(st["flags"] & 1)
    return st.get(PRESSURE, 1.0) > 1.01 and abs(st[PRESSURE] - 1 - st[BOOST]) < 1e-3


def turbo_on(st, tweaks):
    return bool(tweaks.get("turbo", 1.0 if is_turbo(st) else 0.0))


def schema(st):
    out = {}
    for k, p in PARAMS.items():
        if "available" in p and not p["available"](st):
            continue
        s = p["stock"](st)
        if p.get("kind") == "choice":
            out[k] = {"label": p["label"], "hint": p.get("hint", ""), "kind": "choice", "stock": s,
                      "options": {str(int(v)): n for v, n in p["options"].items()},
                      "min": min(p["options"]), "max": max(p["options"]), "step": 1, "unit": "", "digits": 0}
            continue
        if p.get("kind") == "toggle":
            out[k] = {"label": p["label"], "hint": p.get("hint", ""), "kind": "toggle", "stock": s,
                      "min": 0.0, "max": 1.0, "step": 1, "unit": "", "digits": 0}
            continue
        step = p["step"]
        # range ends on whole steps, so sliders land on round values (they step from min)
        lo = math.ceil(p["min"](s) / step - 1e-9) * step
        hi = math.floor(p["max"](s) / step + 1e-9) * step
        out[k] = {"label": p["label"], "hint": p.get("hint", ""), "unit": p["unit"], "step": step, "stock": s,
                  "min": round(lo, 6), "max": round(hi, 6), "digits": p.get("digits", 0),
                  "needs": p.get("needs"), "unknown": bool(p.get("unknown", lambda st: False)(st))}
    return out


def compute(st, tweaks):
    """f32 values to write for these tweaks, from stock. Returns ({offset: value}, info)."""
    w = {}
    k = tweaks.get("size", st[DISP]) / st[DISP]
    for off, p in {**SIZE_RULES, **SUMMARY_RULES}.items():
        w[off] = st[off] * k ** p
    w[PEAK_TORQUE_X4] = st[PEAK_TORQUE_X4] * k ** SUMMARY_RULES[0x64]  # stays 4 x peak torque
    # rev range %: the rev-character terms x r move the power band like a cam change. Measured on
    # the XFG at r = 1.25: torque peak rpm x1.136 (= r^0.57), peak torque x0.921 (= r^-0.37);
    # the peak summaries use those exponents (estimates).
    rr = tweaks.get("revrange", 100.0) / 100
    w[0x4C] *= rr
    w[0x50] *= rr
    for off, p in {0x60: 0.57, 0x68: 0.57, 0x64: -0.37, PEAK_TORQUE_X4: -0.37, 0x5C: 0.2}.items():
        w[off] *= rr ** p
    # clutch strength %: E+0x6C x c = clutch torque capacity (user test: 50/100% slip, 300% none): LFS scales it with
    # displacement^(5/3) (bigger engine, bigger clutch) but power % and turbo don't touch it.
    w[CLUTCH_CAP] *= tweaks.get("clutch", 100.0) / 100
    # power %: the whole torque curve x p (torque scale and both friction terms), rpm character kept
    pw = tweaks.get("power", 100.0) / 100
    for off in POWER_SCALED:
        w[off] *= pw
    w[DISP] = st[DISP] * k
    dmass = 0.0
    for p in MASS_PARTS:
        w[p] = st[p] * k
        dmass += st[p] * (k - 1)
    if INERTIA in st and st[INERTIA] > 0:
        per_kg = INERTIA_PER_KG.get(st.get("code")) or INERTIA_RULE * st[INERTIA] / st[MASS_DISPLAY]
        w[INERTIA] = st[INERTIA] + per_kg * dmass
        w[INERTIA_X100] = st[INERTIA_X100] * w[INERTIA] / st[INERTIA]
    mass = tweaks.get("mass", st[MASS_DISPLAY] + dmass)
    if "mass" in tweaks and INERTIA in w:
        # weight changed on top of the engine: assume it's spread like the car's own mass, so this
        # inertia scales with the physics mass (driver included where the car counts it)
        drv = driver_kg(st) or 0.0
        scale = (mass + drv) / (st[MASS_DISPLAY] + dmass + drv)
        w[INERTIA] *= scale
        w[INERTIA_X100] *= scale
    w[MASS_DISPLAY] = mass
    for b in MASS_BASE:
        w[b] = mass + (driver_kg(st) or 0.0)
    if "flags" in st or is_turbo(st):
        on = turbo_on(st, tweaks)
        if on:
            b = tweaks.get("boost", st[BOOST] if is_turbo(st) else DEFAULT_BOOST)
            w[BOOST], w[PRESSURE] = b, 1 + b
            for off in TURBO_CONSTS:
                w[off] = st.get(off, 0.0) if is_turbo(st) else RB4_TURBO[off]
        elif is_turbo(st):  # remove the stock turbo: NA-style values
            w[BOOST], w[PRESSURE] = 1.0, 1.0
            for off in TURBO_CONSTS:
                if off in st:
                    w[off] = st[off]
        else:  # NA car staying NA: stock values
            w[BOOST], w[PRESSURE] = st[BOOST], st[PRESSURE]
            for off in TURBO_CONSTS:
                if off in st:
                    w[off] = st[off]
        if "flags" in st:
            w[ENGINE_FLAGS] = ("i32", (st["flags"] | 1) if on else (st["flags"] & ~1))
    if "cyl" in st:
        w[CYL] = ("u8", int(tweaks.get("cyl", st["cyl"])))
        w[LAYOUT] = ("u8", int(tweaks.get("layout", st["layout"])))
    w[REV] = tweaks.get("rev", st[REV] * RADS_TO_RPM) / RADS_TO_RPM
    w[IDLE] = tweaks.get("idle", st[IDLE] * RADS_TO_RPM) / RADS_TO_RPM
    # turbo in the estimate: torque roughly follows intake pressure (1 + boost) relative to stock
    stock_p = 1 + (st[BOOST] if is_turbo(st) else 0.0)
    now_p = 1 + (tweaks.get("boost", st[BOOST] if is_turbo(st) else DEFAULT_BOOST) if turbo_on(st, tweaks) else 0.0)
    tf = now_p / stock_p
    info = {"peak_torque": w[0x64] * tf, "peak_power_kw": w[0x5C] / 1000 * tf, "mass": mass,
            "peak_power_rpm": w[0x60] * RADS_TO_RPM, "peak_torque_rpm": w[0x68] * RADS_TO_RPM}
    return w, info


def pack(v):
    """Values are f32, or ("i32", n) / ("u8", n) for integer fields."""
    if isinstance(v, tuple):
        return struct.pack("<i", v[1]) if v[0] == "i32" else bytes([v[1]])
    return struct.pack("<f", v)


def write(m, e, values):
    for off, v in values.items():
        m.write(e + off, pack(v))


def holds_value(m, e, off, v, tol=1e-4):
    if isinstance(v, tuple):
        if v[0] == "u8":
            return m.read(e + off, 1)[0] == v[1]
        return struct.unpack("<i", m.read(e + off, 4))[0] == v[1]
    return abs(rf32(m, e + off) - v) <= tol * max(1.0, abs(v))


def live_holds(st, tweaks):
    """Live state to keep writing every tick (not part of the stock-derived values)."""
    h = {}
    if tweaks.get("noclutchheat"):
        h[CLUTCH_HEAT] = 0.0  # written only when warm (see CLUTCH_COOL_ABOVE): each write is a CRC message
    if is_turbo(st) and not turbo_on(st, tweaks):
        for off in LIVE_BOOST:  # the turbo simulation stops, its last boost would stay applied
            h[off] = 0.0
    return h


def matches(m, e, values, tol=1e-4):
    """Does memory still hold these values (i.e. it's the object we wrote, not a rebuild)?"""
    for off in (DISP, 0x44, REV, MASS_DISPLAY):
        if off in values:
            v = values[off]
            if abs(rf32(m, e + off) - v) > tol * max(1.0, abs(v)):
                return False
    return True


def position(m, e):
    return tuple(v / 65536 for v in struct.unpack("<3i", m.read(e + POS, 12)))


# ---------------------------------------------------------------- profiles
def load_profiles():
    try:
        with open(PROFILES) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_profiles(profiles):
    tmp = PROFILES + ".tmp"
    with open(tmp, "w") as f:
        json.dump(profiles, f, indent=2, sort_keys=True)
    os.replace(tmp, PROFILES)


def clean(tweaks, st):
    """Keep only known params that differ from stock, clamped to their range."""
    out = {}
    sch = schema(st)
    for key, v in tweaks.items():
        if key not in sch or v is None:
            continue
        v = min(max(float(v), sch[key]["min"]), sch[key]["max"])
        if sch[key].get("kind") == "toggle":
            v = 1.0 if v >= 0.5 else 0.0
        elif sch[key].get("kind") == "choice" or key in ("cyl", "steer"):
            v = float(round(v))
        if sch[key].get("unknown") or abs(v - sch[key]["stock"]) > 1e-6 * max(1.0, abs(v)):
            out[key] = v
    return out


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- engine sound model
SIG_BYTES = bytes.fromhex("17b75139")  # f32 0.0002 at E+0 (engine object signature)


def find_sound_copies(m, e, st, find_bytes):
    """The engine sound model keeps its own copies of displacement + cylinders/layout (two per car,
    on the heap). Find them by pattern: f32 displacement, then cyl u8, layout u8, 0, 0, then the
    engine's +0x0C value. Excludes the engine object itself and LFS.exe's data (demo car blocks)."""
    disp = struct.pack("<f", st[DISP])
    nxt = struct.pack("<f", st[BOOST])  # stock +0x0C: our turbo setting may have changed the live one
    exe = [(a, b) for a, b, perms, path in m.maps() if path.lower().endswith("lfs.exe")]
    exe_lo, exe_hi = (min(a for a, _ in exe), max(b for _, b in exe) + 0x2000000) if exe else (0, 0)
    out = []
    for a in find_bytes(m, disp, writable=True):
        if a == e + DISP or exe_lo <= a < exe_hi:  # exe_hi covers .data/.bss after the last mapping
            continue
        if m.read(a - 4, 4) == SIG_BYTES:  # that's an engine object (this or another car), not sound
            continue
        b = m.read(a + 4, 8)
        if b and 1 <= b[0] <= 16 and b[1] <= 2 and b[2:4] == b"\0\0" and b[4:8] == nxt:
            out.append(a + 4)
    return out


def sound_ok(m, addr, st):
    """Still the sound copy we found (displacement in front of it unchanged)?"""
    return m.read(addr - 4, 4) == struct.pack("<f", st[DISP])


def same_model(a, b):
    """Do two stock records describe the same car model's engine (displacement, torque per cc, rev limit)?"""
    try:
        return all(abs(a[o] - b[o]) <= 1e-3 * max(1.0, abs(b[o])) for o in (DISP, TORQUE_PER_CC, REV))
    except KeyError:
        return True


# ---------------------------------------------------------------- tyre state
def read_tyres(m, e):
    """Raw tyre element bytes per wheel (4 x TYRE_LEN), or None if they don't look like tyres."""
    out = []
    for blk in TYRE_BLOCKS:
        b = m.read(e + blk + 8, TYRE_LEN)
        if not b or len(b) < TYRE_LEN:
            return None
        x0, v0 = struct.unpack_from("<2f", b, 0)
        if not (0.001 < x0 < 0.05 and 1e3 < v0 < 1e6):
            return None
        out.append(bytes(b))
    return out


def tyre_calibrate(tyres, airs_c):
    """Per-wheel constant k: temperature (K) = heat / tread / k. Calibrated while each tyre is at its
    (OutSim) air temperature: only call with a cold, even set of tyres. airs_c in TYRE_BLOCKS order."""
    ks = []
    for b, air in zip(tyres, airs_c):
        f = struct.unpack(f"<{TYRE_LEN // 4}f", b)
        r = [f[j * 9 + 2 * t + 1] / f[j * 9 + 2 * t] for j in range(TYRE_ELEMS) for t in range(3)]
        ks.append(sum(r) / len(r) / (air + 273.15))
    return ks


# OutSim wheel order is rear left, rear right, front left, front right; TYRE_BLOCKS are front left,
# front right, rear left, rear right (blocks 2/3 got hot in the burnout test)
OUTSIM_TO_BLOCKS = (2, 3, 0, 1)


def tyre_temps(cur, ks):
    """Average surface temperature (C) per wheel."""
    out = []
    for b, k in zip(cur, ks):
        f = struct.unpack(f"<{TYRE_LEN // 4}f", b)
        r = [f[j * 9 + 2 * t + 1] / f[j * 9 + 2 * t] / k for j in range(TYRE_ELEMS) for t in range(3)]
        out.append(sum(r) / len(r) - 273.15)
    return out


def tyre_targets(cur, fresh, ks, temp_c=None, nowear=False):
    """New tyre bytes per wheel, or None for a wheel that's already close enough (each external write
    shows a 'CRC CHANGED' message, so only write when it matters). fresh: tyres at calibration time
    (tread for no-wear, carcass/surface heat ratio)."""
    out = []
    tk = temp_c + 273.15 if temp_c is not None else None
    for c, f, k in zip(cur, fresh, ks):
        cv = list(struct.unpack(f"<{TYRE_LEN // 4}f", c))
        fv = struct.unpack(f"<{TYRE_LEN // 4}f", f)
        new = cv[:]
        for j in range(TYRE_ELEMS):
            o = j * 9
            for t in range(3):
                xi, vi = o + 2 * t, o + 2 * t + 1
                if nowear:
                    new[xi] = fv[xi]
                if tk is not None:
                    new[vi] = tk * new[xi] * k
            if tk is not None:  # carcass: same ratio to surface heat as when fresh
                vmean = sum(new[o + 2 * t + 1] for t in range(3)) / 3
                fmean = sum(fv[o + 2 * t + 1] for t in range(3)) / 3
                new[o + 6] = vmean * fv[o + 6] / fmean
                new[o + 7] = vmean * fv[o + 7] / fmean
        dev = max(abs(a - b) / max(1e-9, abs(b)) for a, b in zip(cv, new))
        out.append(struct.pack(f"<{TYRE_LEN // 4}f", *new) if dev > 0.004 else None)
    return out


def tyres_uniform(tyres, tol=0.004):
    """Just after a spawn every tyre element has the same temperature (heat/tread ratio identical
    within a wheel). After driving they differ. Used to only calibrate on genuinely fresh tyres,
    whatever temperature they start at (race cars start pre-warmed)."""
    for b in tyres:
        f = struct.unpack(f"<{TYRE_LEN // 4}f", b)
        r = [f[j * 9 + 2 * t + 1] / f[j * 9 + 2 * t] for j in range(TYRE_ELEMS) for t in range(3)]
        lo, hi = min(r), max(r)
        if hi - lo > tol * hi:
            return False
    return True
