#!/usr/bin/env python3
"""Find every loaded car block in LFS.exe .data and print fields side by side."""
import json
import os
import socket
import struct
import sys

SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "lfstweak.sock")
CARS = "UF1 XFG XRG LX4 LX6 RB4 FXO XRT RAC FZ5 UFR XFR FXR XRR FZR MRT FBM FOX FO8 BF1".split()


def call(*argv):
    s = socket.socket(socket.AF_UNIX)
    s.connect(SOCK)
    s.sendall(json.dumps({"argv": list(argv)}).encode() + b"\n")
    return json.loads(s.makefile().readline())["text"]


def exe_data_range():
    lo = hi = None
    lines = call("maps").splitlines()
    for i, l in enumerate(lines):
        if l.endswith("LFS.exe") and lo is None:
            # header, then .text, .rdata, .data (rw)
            for l2 in lines[i + 1:]:
                a, b = (int(x, 16) for x in l2.split()[0].split("-"))
                if l2.split()[1].startswith("rw"):
                    return a, b
    return None


def read_bytes(addr, n):
    txt = call("read", hex(addr), "u32", str(n // 4))
    return b"".join(struct.pack("<I", int(l.split()[1])) for l in txt.splitlines())


def find_blocks():
    lo, hi = exe_data_range()
    out = {}
    for c in CARS:
        hits = call("bytes", (c.encode() + b"\0").hex()).splitlines()[1:]
        for h in hits:
            a = int(h.split()[0], 16)
            if lo <= a < hi:
                raw = read_bytes(a, 8)
                mass = struct.unpack_from("<f", raw, 4)[0]
                if 100 < mass < 3000:
                    out[c] = a
                    break
    return out


def main():
    blocks = find_blocks()
    pre = int(sys.argv[1], 0) if len(sys.argv) > 1 else 0x24
    post = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x54
    data = {c: read_bytes(a - pre, pre + post) for c, a in blocks.items()}
    names = list(data)
    print("off   " + "".join(f"{n:>12}" for n in names))
    print("addr  " + "".join(f"{blocks[n]:>12x}" for n in names))
    for off in range(0, pre + post, 4):
        rel = off - pre
        row_f, row_h = [], []
        for n in names:
            v = data[n][off:off + 4]
            f = struct.unpack("<f", v)[0]
            i = struct.unpack("<i", v)[0]
            row_h.append(v.hex())
            row_f.append(f"{f:.5g}" if 1e-12 < abs(f) < 1e7 else str(i))
        sign = "-" if rel < 0 else "+"
        print(f"{sign}{abs(rel):#04x} " + "".join(f"{x:>12}" for x in row_f))
        print("      " + "".join(f"{x:>12}" for x in row_h))


if __name__ == "__main__":
    main()
