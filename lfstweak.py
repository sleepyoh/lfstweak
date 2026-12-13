#!/usr/bin/env python3
"""lfstweak - live memory tweaker for Live for Speed running under Wine/Proton on Linux.

Linux (yama ptrace_scope=1) only lets a process touch the memory of its own
descendants, so the daemon launches LFS itself and then serves requests on a
unix socket. This file is the long-lived core (process, memory access,
telemetry, freezing). All commands live in cmds.py, which is reloaded whenever
it changes, so they can be developed without restarting LFS.

  lfstweak.py daemon [--no-launch]   launch LFS via blacksail and serve
  lfstweak.py <command> ...          send a command to the daemon (see 'help')
"""
import collections
import ctypes
import importlib
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

RUN = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
SOCK = os.path.join(RUN, "lfstweak.sock")
LOG = os.path.join(HERE, "daemon.log")
LAUNCH = ["blacksail", "run", "Lfs", "LFS"]
EXE_NAME = "LFS.exe"
OUTSIM_PORT = 30001


def log(*a):
    with open(LOG, "a") as f:
        print(time.strftime("%H:%M:%S"), *a, file=f)


def find_lfs_pid():
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            with open(f"/proc/{p}/comm") as f:
                if f.read().strip() != EXE_NAME:
                    continue
            with open(f"/proc/{p}/cmdline", "rb") as f:
                if b"LFS.exe" in f.read():
                    return int(p)
        except OSError:
            pass
    return None


class Mem:
    def __init__(self, pid):
        self.pid = pid
        self.fd = os.open(f"/proc/{pid}/mem", os.O_RDWR)

    def close(self):
        os.close(self.fd)

    def maps(self):
        out = []
        with open(f"/proc/{self.pid}/maps") as f:
            for line in f:
                parts = line.split(None, 5)
                a, b = (int(x, 16) for x in parts[0].split("-"))
                path = parts[5].strip() if len(parts) > 5 else ""
                out.append((a, b, parts[1], path))
        return out

    def regions(self, writable=True, lo=0, hi=1 << 32):
        for a, b, perms, path in self.maps():
            if "r" not in perms or (writable and "w" not in perms):
                continue
            if b <= lo or a >= hi:
                continue
            if path.startswith("/dev/") or path.startswith("[v"):
                continue
            yield max(a, lo), min(b, hi), perms, path

    def read(self, addr, n):
        try:
            return os.pread(self.fd, n, addr)
        except OSError:
            out = bytearray()
            pos = addr
            while pos < addr + n:
                step = min(4096 - pos % 4096, addr + n - pos)
                try:
                    out += os.pread(self.fd, step, pos)
                except OSError:
                    return bytes(out) if out else None
                pos += step
            return bytes(out)

    def write(self, addr, data):
        return os.pwrite(self.fd, data, addr)


class Core:
    def __init__(self):
        self.lock = threading.RLock()
        self.proc = None
        self.mem = None
        self.pid = None
        self.frozen = {}  # addr -> bytes, rewritten every 20 ms
        self.state = {}  # scratch space for cmds.py (survives reloads)
        self.outsim = collections.deque(maxlen=30000)  # (time, bytes)
        threading.Thread(target=self._freezer, daemon=True).start()
        threading.Thread(target=self._outsim, daemon=True).start()

    def launch(self):
        if find_lfs_pid():
            raise RuntimeError("LFS is already running")
        logf = open(os.path.join(HERE, "game.log"), "ab")
        self.proc = subprocess.Popen(LAUNCH, stdout=logf, stderr=logf, stdin=subprocess.DEVNULL)
        log("launched", LAUNCH, "pid", self.proc.pid)

    def attach(self):
        if self.mem and os.path.exists(f"/proc/{self.pid}"):
            return self.mem
        if self.mem:
            self.mem.close()
        self.mem = None
        pid = find_lfs_pid()
        if not pid:
            raise RuntimeError("LFS.exe is not running")
        self.mem = Mem(pid)  # PermissionError if LFS was not launched by the daemon
        self.pid = pid
        self.frozen.clear()
        log("attached to", pid)
        return self.mem

    def _freezer(self):
        while True:
            time.sleep(0.02)
            if not self.frozen:
                continue
            try:
                m = self.attach()
                for a, data in list(self.frozen.items()):
                    m.write(a, data)
            except Exception:
                pass

    def _outsim(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", OUTSIM_PORT))
        while True:
            data = s.recv(1024)
            self.outsim.append((time.time(), data))


_cmds = {"mod": None, "mtime": 0}


def cmds():
    path = os.path.join(HERE, "cmds.py")
    mt = os.path.getmtime(path)
    if _cmds["mod"] is None:
        _cmds["mod"] = importlib.import_module("cmds")
    elif mt != _cmds["mtime"]:
        _cmds["mod"] = importlib.reload(_cmds["mod"])
        log("reloaded cmds.py")
    _cmds["mtime"] = mt
    return _cmds["mod"]


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        req = json.loads(self.rfile.readline())
        core = self.server.core
        try:
            argv = req["argv"]
            with core.lock:
                if argv[:1] == ["launch"]:
                    core.launch()
                    text = "launching LFS"
                else:
                    text = cmds().handle(core, argv)
            res = {"ok": True, "text": text}
        except Exception as e:
            import traceback
            log(traceback.format_exc())
            res = {"ok": False, "text": f"error: {e!r}"}
        self.wfile.write(json.dumps(res).encode() + b"\n")


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def daemon(no_launch):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER: LFS stays our descendant
    if os.path.exists(SOCK):
        try:
            socket.socket(socket.AF_UNIX).connect(SOCK)
            sys.exit("daemon already running")
        except OSError:
            os.unlink(SOCK)
    core = Core()
    if not no_launch:
        if find_lfs_pid():
            sys.exit("LFS is already running outside lfstweak: quit it first so lfstweak can launch it")
        core.launch()
    srv = Server(SOCK, Handler)
    srv.core = core

    def reaper():
        while True:
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                time.sleep(1)
    threading.Thread(target=reaper, daemon=True).start()
    log("serving on", SOCK)
    print("lfstweak daemon serving on", SOCK, flush=True)
    try:
        srv.serve_forever()
    finally:
        os.unlink(SOCK)


def client(argv):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(SOCK)
    except OSError:
        sys.exit("daemon not running: start it with 'lfstweak.py daemon'")
    s.sendall(json.dumps({"argv": argv}).encode() + b"\n")
    res = json.loads(s.makefile().readline())
    print(res["text"])
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["daemon"]:
        daemon("--no-launch" in sys.argv)
    else:
        sys.exit(client(sys.argv[1:]))
