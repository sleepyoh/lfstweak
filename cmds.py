"""lfstweak commands. Reloaded by the daemon whenever this file changes.

Every command gets the daemon Core (core.attach() -> Mem, core.state for
anything that must survive a reload, core.outsim for telemetry).
"""
import math
import struct
import time

import numpy as np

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
  size N CC                     live engine size change for engine N (relative to stock)
  tel                           latest OutSim telemetry
  curve [SECS]                  torque curve from the last SECS of OutSim (default 60)"""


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


SIZE_FIELDS = {"torque_scale": 0x44, "w1": 0x4C, "w2": 0x50}


def originals(core, m, e):
    """Stock values of an engine object, captured the first time we touch it."""
    orig = core.state.setdefault("orig", {})
    if e not in orig:
        orig[e] = {name: read_field(m, e, name) for name in ENGINE_FIELDS}
        for name, off in SIZE_FIELDS.items():
            orig[e][name] = struct.unpack("<f", m.read(e + off, 4))[0]
    return orig[e]


def set_size(core, idx, new_disp):
    """Emulate LFS rebuilding the engine with a different displacement:
    torque scale ~ disp, rev character ~ disp^(-1/3) (derived from XFG 1.3 vs 2.6 L)."""
    m = core.attach()
    engs = core.state.get("engines") or find_engines(m)
    e = engs[idx]
    o = originals(core, m, e)
    k = float(new_disp) / o["disp"]
    m.write(e + SIZE_FIELDS["torque_scale"], to_bytes("f32", o["torque_scale"] * k))
    m.write(e + SIZE_FIELDS["w1"], to_bytes("f32", o["w1"] * k ** (-1 / 3)))
    m.write(e + SIZE_FIELDS["w2"], to_bytes("f32", o["w2"] * k ** (-1 / 3)))
    m.write(e + ENGINE_FIELDS["disp"][0], to_bytes("f32", float(new_disp)))
    return f"engine {idx}: {o['disp']:.0f} -> {float(new_disp):.0f} cc (x{k:.3f})"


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
