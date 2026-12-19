"""LFS InSim protocol (INSIM_VERSION 10, LFS 0.8D): building and parsing the packets lfstweak uses.

Wire format: byte 0 = packet size / 4, byte 1 = type, byte 2 = ReqI, byte 3 = sub-type or PLID.
Layouts from https://www.lfs.net/programmer/insim. Framing and keep-alives are handled by the
daemon core (lfstweak.py); this module is hot-reloaded with cmds.py.
"""
import math
import struct
import time

INSIM_VERSION = 10

# packet types
ISP = dict(ISI=1, VER=2, TINY=3, SMALL=4, STA=5, SCH=6, SCC=8, CPP=9, MSO=11, MST=13, RST=17, NCN=18,
           CNL=19, NPL=21, PLP=22, PLL=23, LAP=24, MCI=38, MSX=39, ACR=55, CIM=64, AIC=68, AII=69)
ISP_NAME = {v: k for k, v in ISP.items()}
TINY = dict(NONE=0, VER=1, CLOSE=2, PING=3, REPLY=4, SST=7, REN=11, CLR=12, NPL=14, MCI=17, RST=19)
SMALL = dict(AII=11)

# AI control inputs (AIInputVal.Input)
CS = dict(steer=0, throttle=1, brake=2, chup=3, chdn=4, ignition=5, clutch=11, handbrake=12,
          gear=14, send_ai_info=240, repeat_ai_info=241, set_help_flags=253, reset_inputs=254,
          stop_control=255)
PIF_AUTOGEARS, PIF_HELP_B, PIF_AUTOCLUTCH = 8, 64, 512

# IS_STA flags
ISS = dict(GAME=1, REPLAY=2, PAUSED=4, SHIFTU=8, DIALOG=16, FRONT_END=256, MULTI=512, VISIBLE=16384)
CIM_MODES = ["normal", "options", "host_options", "garage", "car_select", "track_select", "shiftu"]


def _pkt(typ, reqi, b3, body=b""):
    raw = bytes([0, typ, reqi, b3]) + body
    raw += b"\0" * (-len(raw) % 4)
    assert len(raw) <= 1020
    return bytes([len(raw) // 4]) + raw[1:]


def _cstr(b):
    return b.split(b"\0", 1)[0].decode("latin-1")


# ---------------------------------------------------------------- building
def isi(name="lfstweak", flags=0, reqi=1, interval=0, prefix=0):
    body = struct.pack("<HHBBH16s16s", 0, flags, INSIM_VERSION, prefix, interval, b"", name.encode())
    return _pkt(ISP["ISI"], reqi, 0, body)


def tiny(sub, reqi=1):
    return _pkt(ISP["TINY"], reqi, TINY[sub] if isinstance(sub, str) else sub)


def small(sub, uval, reqi=1):
    return _pkt(ISP["SMALL"], reqi, SMALL[sub] if isinstance(sub, str) else sub, struct.pack("<I", uval))


def mst(text):
    """A chat message or /command, as if typed into LFS."""
    b = text.encode("latin-1")
    if len(b) > 63:
        raise ValueError("message longer than 63 bytes")
    return _pkt(ISP["MST"], 0, 0, struct.pack("64s", b))


def sch(char, shift=False, ctrl=False):
    """Press a key in LFS (single character; as if typed on the keyboard)."""
    c = ord(char) if isinstance(char, str) else char
    return _pkt(ISP["SCH"], 0, 0, bytes([c, (1 if shift else 0) | (2 if ctrl else 0), 0, 0]))


def scc(plid, cam=255):
    """Point the camera at a player (OutSim reports the viewed car)."""
    return _pkt(ISP["SCC"], 0, 0, bytes([plid, cam, 0, 0]))


def aic(plid, inputs):
    """AI control: inputs = [(input name or number, value, time in 1/100 s), ...] (max 20)."""
    body = b""
    for inp, value, t in inputs:
        body += struct.pack("<BBH", CS[inp] if isinstance(inp, str) else inp, t, value)
    if len(inputs) > 20:
        raise ValueError("at most 20 inputs per IS_AIC")
    return _pkt(ISP["AIC"], 0, plid, body)


# ---------------------------------------------------------------- parsing
def parse(pkt):
    typ = pkt[1]
    d = {"type": ISP_NAME.get(typ, typ), "reqi": pkt[2]}
    if typ == ISP["VER"]:
        d.update(version=_cstr(pkt[4:12]), product=_cstr(pkt[12:18]), insimver=pkt[18])
    elif typ == ISP["TINY"]:
        d.update(sub=pkt[3])
    elif typ == ISP["SMALL"]:
        d.update(sub=pkt[3], uval=struct.unpack_from("<I", pkt, 4)[0])
    elif typ == ISP["STA"]:
        flags = struct.unpack_from("<H", pkt, 8)[0]
        d.update(replay_speed=struct.unpack_from("<f", pkt, 4)[0], flags=flags,
                 flag_names=[k for k, v in ISS.items() if flags & v],
                 cam=pkt[10], view_plid=pkt[11], nump=pkt[12], numconns=pkt[13],
                 race=pkt[15], track=_cstr(pkt[20:26]), weather=pkt[26], wind=pkt[27])
    elif typ == ISP["NPL"]:
        d.update(plid=pkt[3], ucid=pkt[4], ptype=pkt[5], ai=bool(pkt[5] & 2),
                 flags=struct.unpack_from("<H", pkt, 6)[0], name=_cstr(pkt[8:32]),
                 plate=_cstr(pkt[32:40]), car=_cstr(pkt[40:44]), h_mass=pkt[64], h_tres=pkt[65],
                 nump=pkt[73])
    elif typ in (ISP["PLL"], ISP["PLP"]):
        d.update(plid=pkt[3])
    elif typ == ISP["MSO"]:
        d.update(ucid=pkt[4], plid=pkt[5], usertype=pkt[6], text=_cstr(pkt[8:]))
    elif typ == ISP["ACR"]:
        d.update(ucid=pkt[4], admin=pkt[5],
                 result={1: "processed", 2: "rejected", 3: "unknown command"}.get(pkt[6], pkt[6]),
                 text=_cstr(pkt[8:]))
    elif typ == ISP["CIM"]:
        mode = pkt[5]
        d.update(ucid=pkt[4], mode=CIM_MODES[mode] if mode < len(CIM_MODES) else mode, submode=pkt[6])
    elif typ == ISP["RST"]:
        d.update(laps=pkt[4], qual=pkt[5], nump=pkt[6], track=_cstr(pkt[8:14]))
    elif typ == ISP["MCI"]:
        cars = []
        for i in range(pkt[3]):
            node, lap, plid, position, info, _, x, y, z, speed, direction, heading, angvel = \
                struct.unpack_from("<HHBBBBiiiHHHh", pkt, 4 + 28 * i)
            cars.append({"plid": plid, "pos": (x / 65536, y / 65536, z / 65536),
                         "speed": speed * 360 / 32768, "lap": lap, "position": position})
        d.update(cars=cars)
    elif typ == ISP["AII"]:
        ang = struct.unpack_from("<3f", pkt, 4)
        heading, pitch, roll = struct.unpack_from("<3f", pkt, 16)
        accel = struct.unpack_from("<3f", pkt, 28)
        vel = struct.unpack_from("<3f", pkt, 40)
        pos = struct.unpack_from("<3i", pkt, 52)
        d.update(plid=pkt[3], angvel=ang, heading=heading, accel=accel, vel=vel,
                 pos=tuple(p / 65536 for p in pos), aflags=pkt[64], gear=pkt[65] - 1,
                 rpm=struct.unpack_from("<f", pkt, 68)[0],
                 speed=math.sqrt(sum(v * v for v in vel)) * 3.6)
    return d


def update(state, pkt, t=None):
    """Fold one received packet into state (players, sta, cim, recent log, latest AII per PLID)."""
    d = parse(pkt)
    d["t"] = t or time.time()
    state["seq"] = d["seq"] = state.get("seq", 0) + 1
    players = state.setdefault("players", {})
    typ = d["type"]
    if typ == "NPL" and d["nump"]:
        players[d["plid"]] = d
    elif typ == "TINY" and d["sub"] in (TINY["CLR"], TINY["REN"]):  # all players cleared / race end
        if d["sub"] == TINY["CLR"]:
            players.clear()
    elif typ == "PLL":
        players.pop(d["plid"], None)
    elif typ == "STA":
        state["sta"] = d
    elif typ == "CIM":
        state["cim"] = d
    elif typ == "VER":
        state["ver"] = d
    elif typ == "RST":
        state["rst"] = d
    elif typ == "MCI":
        # one MCI packet holds up to 16 cars; merge packets that arrive together
        prev = state.get("mci")
        if prev and d["t"] - prev["t"] < 0.05:
            prev["cars"].update({c["plid"]: c for c in d["cars"]})
        else:
            state["mci"] = {"t": d["t"], "cars": {c["plid"]: c for c in d["cars"]}}
        return d  # too frequent for the log
    elif typ == "AII":
        state.setdefault("aii", {})[d["plid"]] = d
    log = state.setdefault("log", [])
    log.append(d)
    del log[:-200]
    return d
