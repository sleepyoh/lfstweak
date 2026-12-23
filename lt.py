"""Tiny client helpers for scripting against the lfstweak daemon."""
import json
import os
import socket
import struct

SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "lfstweak.sock")


def call(*argv):
    s = socket.socket(socket.AF_UNIX)
    s.connect(SOCK)
    s.sendall(json.dumps({"argv": [str(a) for a in argv]}).encode() + b"\n")
    res = json.loads(s.makefile().readline())
    if not res["ok"]:
        raise RuntimeError(res["text"])
    return res["text"]


def candidates():
    out = []
    for line in call("list", 10_000_000).splitlines():
        if line.startswith("..."):
            continue
        out.append(int(line.split()[0], 16))
    return out


def raw(addr, n):
    txt = call("read", hex(addr), "u32", (n + 3) // 4)
    vals = []
    for line in txt.splitlines():
        v = line.split()[1]
        if v == "??":
            return None
        vals.append(int(v))
    return struct.pack(f"<{len(vals)}I", *vals)[:n]


def f32(b, off):
    return struct.unpack_from("<f", b, off)[0]


def i32(b, off):
    return struct.unpack_from("<i", b, off)[0]
