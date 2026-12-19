"""lfstweak commands. Reloaded by the daemon whenever this file changes.

Every command gets the daemon Core (core.attach() -> Mem, core.state for
anything that must survive a reload, core.outsim for telemetry).
"""
import math
import struct
import time

import numpy as np

import insim

TYPES = {
    "u8": "u1", "i8": "i1", "u16": "<u2", "i16": "<i2",
    "u32": "<u4", "i32": "<i4", "f32": "<f4", "f64": "<f8",
}
CHUNK = 64 << 20
RADS_TO_RPM = 30 / math.pi

HELP = """commands:
  status | maps | where ADDR | launch
  scan TYPE eq V | range A B | any   [tol=] [align=] [lo=0x..] [hi=0x..]   TYPE: f32 f64 i32 u32 i16 u16 u8 i8
  next eq V | range A B | changed | unchanged | inc | dec | incby D | decby D   [tol=]
  undo | list [N]
  read ADDR TYPE [N] | write ADDR TYPE V | writeall V | freeze ADDR TYPE V | unfreeze [ADDR|all]
  dump ADDR [LEN] | str TEXT [wide] | bytes HEX
  engines                       find all engine objects
  eng N FIELD VALUE             set a field on engine N (fields: idle rev disp cyl layout)
  size N CC                     live engine size for engine N, relative to stock: torque, friction,
                                rev character, peak summaries and engine mass, like an LFS rebuild
  tel                           latest OutSim telemetry
  curve [SECS]                  torque curve from the last SECS of OutSim (default 60)
InSim (LFS launched with /insim=29999):
  insim                         connect, show version and game state
  say TEXT                      type a chat message or /command into LFS (e.g. say /ai)
  players                       players in the race (PLID, car, AI or not)
  game [N]                      game state + last N InSim events
  view PLID [VIEW]              camera on a player; VIEW follow heli cam driver custom (default driver:
                                OutSim only sends in driver/custom view)
  aic PLID INPUT=VAL[:T] ...    AI control (throttle brake clutch steer chup chdn gear ...; T in 1/100 s)
  aii PLID                      AI car info: gear, rpm, speed"""


# ---------------------------------------------------------------- helpers
def parse_num(s, typ):
    s = str(s)
    return float(s) if typ.startswith("f") else int(s, 0)


def to_bytes(typ, value):
    return np.array([value], dtype=TYPES[typ]).tobytes()


def fmt(v):
    if isinstance(v, (float, np.floating)):
        return f"{float(v):.6g}"
    return str(int(v))


def where(m, addr):
    for a, b, perms, path in m.maps():
        if a <= addr < b:
            name = path.rsplit("/", 1)[-1] if path else "anon"
            return f"{name}+{addr - a:#x} {perms}"
    return "unmapped"


def exe_ranges(m):
    """(base, data_lo, data_hi) of LFS.exe: header mapping, then its rw section."""
    maps = m.maps()
    for i, (a, b, perms, path) in enumerate(maps):
        if path.endswith("/LFS.exe"):
            for a2, b2, p2, _ in maps[i + 1:]:
                if p2.startswith("rw"):
                    return a, a2, b2
    raise RuntimeError("LFS.exe not mapped")


def read_at(m, addrs, typ):
    dt = np.dtype(TYPES[typ])
    size = dt.itemsize
    out = np.zeros(len(addrs), dt)
    ok = np.ones(len(addrs), bool)
    if not len(addrs):
        return out, ok
    gaps = np.nonzero(np.diff(addrs) > 65536)[0] + 1
    starts = np.concatenate(([0], gaps))
    ends = np.concatenate((gaps, [len(addrs)]))
    for s, e in zip(starts, ends):
        base = int(addrs[s])
        span = int(addrs[e - 1]) + size - base
        buf = m.read(base, span)
        if not buf or len(buf) < span:
            ok[s:e] = False
            continue
        raw = np.frombuffer(buf, np.uint8)
        offs = (addrs[s:e] - base).astype(np.int64)
        out[s:e] = raw[offs[:, None] + np.arange(size)].copy().view(dt).ravel()
    return out, ok


def find_bytes(m, pat, writable=False):
    hits = []
    for ra, rb, perms, path in m.regions(writable):
        for cs in range(ra, rb, CHUNK):
            buf = m.read(cs, min(CHUNK + len(pat), rb - cs))
            if not buf:
                continue
            i = buf.find(pat)
            while i != -1 and i < CHUNK:
                hits.append(cs + i)
                i = buf.find(pat, i + 1)
    return hits


# ---------------------------------------------------------------- scanning
def cond(arr, op, a, b, tol):
    if op == "eq":
        if arr.dtype.kind == "f":
            return np.abs(arr.astype(np.float64) - a) <= tol
        return arr == a
    if op == "range":
        return (arr >= a) & (arr <= b)
    if op == "any":
        return np.ones(arr.shape, bool)
    raise ValueError(f"bad op {op}")


def first_scan(core, typ, op, a=None, b=None, tol=None, align=None, lo=0, hi=1 << 32):
    m = core.attach()
    dt = np.dtype(TYPES[typ])
    size = dt.itemsize
    align = align or min(size, 4)
    if dt.kind == "f" and op == "eq" and tol is None:
        tol = max(abs(a) * 1e-4, 1e-6)
    if op == "any":
        total = sum(rb - ra for ra, rb, _, _ in m.regions(True, lo, hi))
        if total > 256 << 20:
            raise ValueError(f"'any' over {total >> 20} MiB is too big: narrow it with lo/hi")
    A, V = [], []
    for ra, rb, _, _ in m.regions(True, lo, hi):
        for cs in range(ra, rb, CHUNK):
            buf = m.read(cs, min(CHUNK, rb - cs))
            if not buf:
                continue
            for k in range(0, size, align):
                n = (len(buf) - k) // size
                if n <= 0:
                    continue
                arr = np.frombuffer(buf, dt, count=n, offset=k)
                with np.errstate(invalid="ignore"):
                    idx = np.nonzero(cond(arr, op, a, b, tol))[0]
                if len(idx):
                    A.append(cs + k + idx.astype(np.int64) * size)
                    V.append(arr[idx].copy())
    addrs = np.concatenate(A) if A else np.empty(0, np.int64)
    vals = np.concatenate(V) if V else np.empty(0, dt)
    order = np.argsort(addrs, kind="stable")
    st = core.state
    st["history"] = []
    st["typ"], st["addrs"], st["vals"] = typ, addrs[order], vals[order]
    return len(order)


def next_scan(core, op, a=None, b=None, tol=None):
    st = core.state
    if st.get("addrs") is None:
        raise ValueError("no scan yet")
    new, ok = read_at(core.attach(), st["addrs"], st["typ"])
    old = st["vals"]
    isf = new.dtype.kind == "f"
    n64, o64 = new.astype(np.float64), old.astype(np.float64)
    if tol is None:
        tol = max(abs(a) * 1e-4, 1e-6) if (isf and a is not None) else 0
    with np.errstate(invalid="ignore"):
        if op in ("eq", "range"):
            mask = cond(new, op, a, b, tol)
        elif op == "changed":
            mask = n64 != o64
        elif op == "unchanged":
            mask = n64 == o64
        elif op == "inc":
            mask = n64 > o64
        elif op == "dec":
            mask = n64 < o64
        elif op == "incby":
            mask = np.abs(n64 - o64 - a) <= tol
        elif op == "decby":
            mask = np.abs(o64 - n64 - a) <= tol
        else:
            raise ValueError(f"bad op {op}")
    mask &= ok
    st["history"] = (st["history"] + [(st["addrs"], st["vals"])])[-8:]
    st["addrs"], st["vals"] = st["addrs"][mask], new[mask]
    return len(st["addrs"])


def listing(core, n):
    st = core.state
    if st.get("addrs") is None:
        return "no scan"
    m = core.attach()
    cur, ok = read_at(m, st["addrs"][:n], st["typ"])
    lines = [f"{int(a):08x}  {fmt(v) if o else '??':>14}  {where(m, int(a))}"
             for a, v, o in zip(st["addrs"][:n], cur, ok)]
    if len(st["addrs"]) > n:
        lines.append(f"... {len(st['addrs']) - n} more")
    return "\n".join(lines)


def dump(m, addr, n):
    buf = m.read(addr, n) or b""
    out = [where(m, addr)]
    for i in range(0, len(buf) - len(buf) % 4, 16):
        row = buf[i:i + 16]
        hx = " ".join(row[j:j + 4].hex() for j in range(0, len(row), 4))
        fl = " ".join(f"{struct.unpack_from('<f', row, j)[0]:>11.5g}" for j in range(0, len(row) - 3, 4))
        asc = "".join(chr(c) if 32 <= c < 127 else "." for c in row)
        out.append(f"{addr + i:08x}  {hx:<35}  {fl}  |{asc}|")
    return "\n".join(out)


# ---------------------------------------------------------------- engines
ENGINE_SIG = bytes.fromhex("17b75139")  # f32 0.0002, constant at E+0
# field: (offset from E, type, scale for display)
ENGINE_FIELDS = {
    "idle": (-0x04, "f32", RADS_TO_RPM),
    "disp": (0x04, "f32", 1),
    "cyl": (0x08, "u8", 1),
    "layout": (0x09, "u8", 1),
    "f0c": (0x0C, "f32", 1),
    "f10": (0x10, "f32", 1),
    "f14": (0x14, "f32", 1),
    "inertia": (0x18, "f32", 1),
    "f1c": (0x1C, "f32", 1),
    "rev": (0x24, "f32", RADS_TO_RPM),
    "f28": (0x28, "f32", 1),
}


def read_field(m, e, name):
    off, typ, scale = ENGINE_FIELDS[name]
    raw = m.read(e + off, np.dtype(TYPES[typ]).itemsize)
    return np.frombuffer(raw, TYPES[typ])[0] * scale


def find_engines(m):
    out = []
    for e in find_bytes(m, ENGINE_SIG, writable=True):
        b = m.read(e - 4, 0x30)
        if not b or len(b) < 0x30:
            continue
        idle, disp, cyl = struct.unpack_from("<f", b, 0)[0], struct.unpack_from("<f", b, 8)[0], b[12]
        rev = struct.unpack_from("<f", b, 0x28)[0]
        if 30 < idle < 500 and 40 < disp < 20000 and 1 <= cyl <= 16 and idle < rev < 3000:
            out.append(e)
    return out


def engines_table(core):
    m = core.attach()
    engs = find_engines(m)
    core.state["engines"] = engs
    if not engs:
        return "no engine objects found (is a car loaded?)"
    names = list(ENGINE_FIELDS)
    lines = ["#  addr      " + " ".join(f"{n:>8}" for n in names)]
    for i, e in enumerate(engs):
        vals = [read_field(m, e, n) for n in names]
        lines.append(f"{i:<2} {e:08x}  " + " ".join(f"{v:>8.5g}" for v in vals))
    return "\n".join(lines)


# What LFS changes when it rebuilds an engine with displacement x k: offset from E -> exponent
# of k. From XFG 1.3 L vs LFS's own 2.6 L build (NOTES.md, session 2026-12-14).
SIZE_RULES = {
    -0x0C: 2,          # friction-ish
    -0x08: 5 / 3,      # friction-ish
    0x44: 1,           # torque scale (= f14 * disp)
    0x4C: -1 / 3,      # rev character
    0x50: -1 / 3,      # rev character
    0x6C: 5 / 3,
}
# Summary fields (peak power/torque and their rpm). LFS computes these from the curve; we
# only have one data point (k = 2), so these are power-law fits to it, not exact for other k.
SUMMARY_RULES = {
    0x5C: math.log2(126595 / 85603),   # peak power W
    0x60: math.log2(562.9 / 736.3),    # peak power rad/s
    0x64: math.log2(249.61 / 129.66),  # peak torque Nm
    0x68: math.log2(435.2 / 569.4),    # peak torque rad/s
}
PEAK_TORQUE_X4 = 0x34  # = 4 x peak torque (XFG and FZ50 both)
# Engine mass parts in the car object (static), each x k; the total gets the sum of the deltas.
MASS_PARTS = (0x27C, 0x280, 0x298)
MASS_TOTAL = 0x29C
SIZE_OFFSETS = (*SIZE_RULES, *SUMMARY_RULES, PEAK_TORQUE_X4, *MASS_PARTS, MASS_TOTAL)


def rf32(m, addr):
    return struct.unpack("<f", m.read(addr, 4))[0]


def wf32(m, addr, v):
    m.write(addr, to_bytes("f32", float(v)))


def originals(core, m, e):
    """Stock values of an engine object, captured the first time we touch it, and again
    if LFS rebuilt it in place (displacement no longer what we last left there)."""
    orig = core.state.setdefault("orig", {})
    o = orig.get(e)
    if o is not None:
        # what we last left in memory (stock, or our last size write)
        want = o.get("written", {0x04: o["disp"], 0x44: o["raw"][0x44]})
        if any(abs(rf32(m, e + off) - v) > 1e-4 * abs(v) for off, v in want.items()):
            o = None
    if o is None:
        o = {name: read_field(m, e, name) for name in ENGINE_FIELDS}
        o["raw"] = {off: rf32(m, e + off) for off in SIZE_OFFSETS}
        orig[e] = o
    return o


def check_size_sig(m, e, o):
    """Refuse to write unless the stock values look like an engine + car object as we know it."""
    r = o["raw"]
    ok = (abs(r[PEAK_TORQUE_X4] - 4 * r[0x64]) < 0.01 * r[0x64]        # +0x34 = 4 x peak torque
          and abs(r[0x44] - o["inertia"] * o["disp"]) < 0.01 * r[0x44]  # torque scale = +0x18 x disp
          and 0 < r[0x60] < 3000 and 0 < r[0x68] < 3000
          and all(0 < r[p] < r[MASS_TOTAL] for p in MASS_PARTS)
          and 100 < r[MASS_TOTAL] < 5000)
    if not ok:
        raise ValueError(f"engine at {e:08x} doesn't match the known layout; not writing")


def set_size(core, idx, new_disp):
    """Emulate LFS rebuilding the engine with a different displacement (see SIZE_RULES)."""
    m = core.attach()
    engs = core.state.get("engines") or find_engines(m)
    e = engs[idx]
    o = originals(core, m, e)
    check_size_sig(m, e, o)
    r = o["raw"]
    k = float(new_disp) / o["disp"]
    for off, p in {**SIZE_RULES, **SUMMARY_RULES}.items():
        wf32(m, e + off, r[off] * k ** p)
    wf32(m, e + PEAK_TORQUE_X4, 4 * r[0x64] * k ** SUMMARY_RULES[0x64])
    dmass = sum(r[p] * (k - 1) for p in MASS_PARTS)
    for p in MASS_PARTS:
        wf32(m, e + p, r[p] * k)
    wf32(m, e + MASS_TOTAL, r[MASS_TOTAL] + dmass)
    wf32(m, e + ENGINE_FIELDS["disp"][0], new_disp)
    o["written"] = {off: rf32(m, e + off) for off in (0x04, 0x44)}
    return (f"engine {idx}: {o['disp']:.0f} -> {float(new_disp):.0f} cc (x{k:.3f})\n"
            f"  est. peak {r[0x64] * k ** SUMMARY_RULES[0x64]:.1f} Nm, "
            f"{r[0x5C] * k ** SUMMARY_RULES[0x5C] / 1000:.1f} kW; "
            f"mass {r[MASS_TOTAL]:.1f} -> {r[MASS_TOTAL] + dmass:.1f} kg")


def set_engine(core, idx, name, value):
    m = core.attach()
    engs = core.state.get("engines") or find_engines(m)
    e = engs[idx]
    off, typ, scale = ENGINE_FIELDS[name]
    v = float(value) / scale
    m.write(e + off, to_bytes(typ, v if typ.startswith("f") else int(round(v))))
    return f"engine {idx} {name} = {read_field(m, e, name):.6g}"


# ---------------------------------------------------------------- OutSim
def parse_outsim(d):
    """OutSim2 with Opts 1ff (280 bytes)."""
    if len(d) < 112 or d[:4] != b"LFST":
        return None
    vel = struct.unpack_from("<3f", d, 48)
    return {
        "time": struct.unpack_from("<I", d, 8)[0],
        "speed": math.sqrt(sum(v * v for v in vel)) * 3.6,
        "accel": struct.unpack_from("<3f", d, 36),
        "throttle": struct.unpack_from("<f", d, 72)[0],
        "brake": struct.unpack_from("<f", d, 76)[0],
        "clutch": struct.unpack_from("<f", d, 84)[0],
        "gear": d[92] - 1,
        "rpm": struct.unpack_from("<f", d, 96)[0] * RADS_TO_RPM,
        "torque": struct.unpack_from("<f", d, 100)[0],
    }


def tel(core):
    if not core.outsim:
        return "no OutSim data (is OutSim enabled in cfg.txt and are you driving?)"
    t, d = core.outsim[-1]
    p = parse_outsim(d)
    age = time.time() - t
    return (f"age {age:.1f}s  gear {p['gear']}  {p['rpm']:.0f} rpm  {p['speed']:.1f} km/h  "
            f"throttle {p['throttle']:.2f}  torque@WOT {p['torque']:.1f} Nm  "
            f"power@WOT {p['torque'] * p['rpm'] / RADS_TO_RPM / 1000:.1f} kW")


def curve(core, secs=60.0, step=250):
    now = time.time()
    bins = {}
    for t, d in list(core.outsim):
        if now - t > secs:
            continue
        p = parse_outsim(d)
        if not p or p["rpm"] < 500 or p["torque"] <= 0:
            continue
        bins.setdefault(int(p["rpm"] // step) * step, []).append(p["torque"])
    if not bins:
        return f"no samples in the last {secs:.0f}s"
    lines = ["   rpm   torque Nm   power kW    hp   samples"]
    best = (0, 0)
    for r in sorted(bins):
        tq = float(np.median(bins[r]))
        kw = tq * (r + step / 2) / RADS_TO_RPM / 1000
        best = max(best, (kw, r))
        lines.append(f"{r:>6}   {tq:>9.1f}   {kw:>8.1f}  {kw * 1.341:>5.0f}   {len(bins[r]):>6}")
    lines.append(f"peak power ~{best[0]:.1f} kW ({best[0] * 1.341:.0f} hp) around {best[1]} rpm")
    return "\n".join(lines)


# ---------------------------------------------------------------- InSim
def pump(core):
    """Fold everything InSim sent since last time into core.state['is']."""
    st = core.state.setdefault("is", {})
    while core.insim_in:
        t, pkt = core.insim_in.popleft()
        insim.update(st, pkt, t)
    return st


def wait_for(core, pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        st = pump(core)
        r = pred(st)
        if r:
            return r
        time.sleep(0.02)
    return None


def game_summary(st):
    out = []
    if "ver" in st:
        v = st["ver"]
        out.append(f"LFS {v['product']} {v['version']}, InSim {v['insimver']}")
    if "sta" in st:
        a = st["sta"]
        race = {0: "no race", 1: "race", 2: "qualifying"}.get(a["race"], a["race"])
        out.append(f"track {a['track'] or '-'}  {race}  players {a['nump']}  viewing PLID {a['view_plid']}  "
                   f"flags {' '.join(a['flag_names'])}")
    if "cim" in st:
        out.append(f"screen: {st['cim']['mode']}")
    return "\n".join(out)


def cmd_insim(core, args, pos, kw):
    fresh = core.insim_connect()
    if fresh:
        core.state["is"] = {}
        core.insim_send(insim.isi(reqi=1))
    else:
        pump(core).pop("ver", None)
        core.insim_send(insim.tiny("VER", reqi=1))
    if not wait_for(core, lambda st: st.get("ver")):
        return "connected but no IS_VER reply (InSim version mismatch?)"
    for sub in ("SST", "NPL"):
        core.insim_send(insim.tiny(sub, reqi=2))
    wait_for(core, lambda st: st.get("sta"), 1.0)
    time.sleep(0.2)
    return ("connected\n" if fresh else "already connected\n") + game_summary(pump(core))


def cmd_say(core, args, pos, kw):
    core.insim_send(insim.mst(" ".join(args)))
    time.sleep(0.3)
    st = pump(core)
    replies = [d["text"] + (f" [{d['result']}]" if "result" in d else "")
               for d in st.get("log", [])[-10:] if d["type"] in ("MSO", "ACR") and time.time() - d["t"] < 1]
    return "\n".join(replies) or "sent"


def cmd_players(core, args, pos, kw):
    pump(core)["players"] = {}
    core.insim_send(insim.tiny("NPL", reqi=3))
    time.sleep(0.3)
    pl = pump(core).get("players", {})
    if not pl:
        return "no players"
    return "\n".join(f"PLID {p['plid']:<3} {p['car']:<4} {'AI ' if p['ai'] else 'you'} {p['name']}"
                     for p in pl.values())


def cmd_game(core, args, pos, kw):
    core.insim_send(insim.tiny("SST", reqi=4))
    time.sleep(0.2)
    st = pump(core)
    n = int(pos[0]) if pos else 15
    lines = [game_summary(st), "--- recent events"]
    for d in st.get("log", [])[-n:]:
        extra = {k: v for k, v in d.items() if k not in ("type", "reqi", "t", "flag_names", "flags")}
        lines.append(f"{time.strftime('%H:%M:%S', time.localtime(d['t']))} {d['type']} {extra}")
    return "\n".join(lines)


VIEWS = {"follow": 0, "heli": 1, "cam": 2, "driver": 3, "custom": 4}


def cmd_view(core, args, pos, kw):
    """OutSim only sends while the viewed car is in driver or custom view, so default to driver."""
    cam = pos[1] if len(pos) > 1 else "driver"
    core.insim_send(insim.scc(int(pos[0]), VIEWS[cam] if cam in VIEWS else int(cam)))
    return "ok"


def cmd_aic(core, args, pos, kw):
    inputs = []
    for name, v in kw.items():
        val, _, t = v.partition(":")
        inputs.append((name, int(val, 0), int(t or 0)))
    core.insim_send(insim.aic(int(pos[0]), inputs))
    return f"sent {len(inputs)} inputs"


def request_aii(core, plid, timeout=1.0):
    t0 = time.time()
    core.insim_send(insim.small("AII", plid, reqi=5))
    return wait_for(core, lambda st: (st.get("aii", {}).get(plid) or {}).get("t", 0) >= t0 and st["aii"][plid],
                    timeout)


def cmd_aii(core, args, pos, kw):
    d = request_aii(core, int(pos[0]))
    if not d:
        return "no IS_AII reply (is that PLID an AI driver?)"
    return (f"gear {d['gear']}  rpm field {d['rpm']:.1f}  speed {d['speed']:.1f} km/h  "
            f"pos ({d['pos'][0]:.0f}, {d['pos'][1]:.0f}, {d['pos'][2]:.1f})  flags {d['aflags']}")


INSIM_CMDS = {"insim": cmd_insim, "say": cmd_say, "players": cmd_players, "game": cmd_game,
              "view": cmd_view, "aic": cmd_aic, "aii": cmd_aii}


# ---------------------------------------------------------------- dispatch
def handle(core, argv):
    if not argv:
        argv = ["help"]
    cmd, args = argv[0], argv[1:]
    kw, pos = {}, []
    for x in args:
        if "=" in x and not x.startswith("0x"):
            k, v = x.split("=", 1)
            kw[k] = v
        else:
            pos.append(x)
    st = core.state

    if cmd == "help":
        return HELP
    if cmd in INSIM_CMDS:
        return INSIM_CMDS[cmd](core, args, pos, kw)
    if cmd == "status":
        from lfstweak import find_lfs_pid
        s = [f"LFS pid: {find_lfs_pid()}",
             f"launcher alive: {core.proc is not None and core.proc.poll() is None}"]
        try:
            m = core.attach()
            rw = sum(b - a for a, b, _, _ in m.regions(True))
            s.append(f"memory access: OK ({rw >> 20} MiB writable below 4G)")
        except Exception as e:
            s.append(f"memory access: FAIL {e!r}")
        s.append(f"candidates: {None if st.get('addrs') is None else len(st['addrs'])} ({st.get('typ')})")
        s.append(f"frozen: {len(core.frozen)}  outsim packets: {len(core.outsim)}")
        return "\n".join(s)
    if cmd == "maps":
        m = core.attach()
        return "\n".join(f"{a:08x}-{b:08x} {p} {(b - a) >> 10:>8}K {path}"
                         for a, b, p, path in m.maps() if a < 1 << 32 and "r" in p)
    if cmd == "where":
        return where(core.attach(), int(pos[0], 0))
    if cmd == "scan":
        typ, op = pos[0], pos[1]
        a = parse_num(pos[2], typ) if len(pos) > 2 else None
        b = parse_num(pos[3], typ) if len(pos) > 3 else None
        t = time.time()
        n = first_scan(core, typ, op, a, b, float(kw["tol"]) if "tol" in kw else None,
                       int(kw["align"]) if "align" in kw else None,
                       int(kw.get("lo", "0"), 0), int(kw.get("hi", hex(1 << 32)), 0))
        return f"{n} candidates ({time.time() - t:.1f}s)" + ("\n" + listing(core, 20) if n <= 20 else "")
    if cmd == "next":
        op = pos[0]
        a = parse_num(pos[1], st["typ"]) if len(pos) > 1 else None
        b = parse_num(pos[2], st["typ"]) if len(pos) > 2 else None
        n = next_scan(core, op, a, b, float(kw["tol"]) if "tol" in kw else None)
        return f"{n} candidates" + ("\n" + listing(core, 20) if n <= 20 else "")
    if cmd == "undo":
        if not st.get("history"):
            raise ValueError("nothing to undo")
        st["addrs"], st["vals"] = st["history"].pop()
        return f"{len(st['addrs'])} candidates"
    if cmd == "list":
        return listing(core, int(pos[0]) if pos else 30)
    if cmd == "read":
        addr, typ = int(pos[0], 0), pos[1]
        cnt = int(pos[2]) if len(pos) > 2 else 1
        size = np.dtype(TYPES[typ]).itemsize
        vals, ok = read_at(core.attach(), np.arange(cnt, dtype=np.int64) * size + addr, typ)
        return "\n".join(f"{addr + i * size:08x}  {fmt(v) if o else '??'}" for i, (v, o) in enumerate(zip(vals, ok)))
    if cmd == "write":
        addr, typ = int(pos[0], 0), pos[1]
        core.attach().write(addr, to_bytes(typ, parse_num(pos[2], typ)))
        return "ok"
    if cmd == "writeall":
        data = to_bytes(st["typ"], parse_num(pos[0], st["typ"]))
        m = core.attach()
        for a in st["addrs"]:
            m.write(int(a), data)
        return f"wrote {len(st['addrs'])}"
    if cmd == "freeze":
        addr, typ = int(pos[0], 0), pos[1]
        core.frozen[addr] = to_bytes(typ, parse_num(pos[2], typ))
        return f"frozen {len(core.frozen)}"
    if cmd == "unfreeze":
        if not pos or pos[0] == "all":
            core.frozen.clear()
        else:
            core.frozen.pop(int(pos[0], 0), None)
        return f"frozen {len(core.frozen)}"
    if cmd == "dump":
        return dump(core.attach(), int(pos[0], 0), int(pos[1], 0) if len(pos) > 1 else 256)
    if cmd == "str":
        pat = pos[0].encode()
        if "wide" in pos:
            pat = pos[0].encode("utf-16-le")
        return fmt_hits(core.attach(), find_bytes(core.attach(), pat))
    if cmd == "bytes":
        return fmt_hits(core.attach(), find_bytes(core.attach(), bytes.fromhex("".join(pos))))
    if cmd == "engines":
        return engines_table(core)
    if cmd == "eng":
        return set_engine(core, int(pos[0]), pos[1], pos[2])
    if cmd == "size":
        return set_size(core, int(pos[0]), pos[1])
    if cmd == "tel":
        return tel(core)
    if cmd == "curve":
        return curve(core, float(pos[0]) if pos else 60.0)
    raise ValueError(f"unknown command {cmd!r} (try help)")


def fmt_hits(m, hits):
    return f"{len(hits)} hits\n" + "\n".join(f"{h:08x}  {where(m, h)}" for h in hits[:200])
