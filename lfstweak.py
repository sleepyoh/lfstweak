#!/usr/bin/env python3
"""lfstweak - live memory tweaker for Live for Speed running under Wine/Proton on Linux.

Linux (yama ptrace_scope=1) only lets a process touch the memory of its own
descendants, so the daemon launches LFS itself and then serves requests on a
unix socket. This file is the long-lived core (process, memory access,
telemetry, InSim link, freezing). All commands live in cmds.py (InSim protocol in
insim.py); both are reloaded whenever they change, so they can be developed without restarting LFS.

  lfstweak.py start [--no-browser]   start everything in the background and open the tweak UI
  lfstweak.py daemon [--no-launch]   launch LFS and serve (foreground)
  lfstweak.py <command> ...          send a command to the daemon (see 'help')

LFSTWEAK_LAUNCH sets the command that starts LFS (see README.md).
"""
import collections
import ctypes
import http.server
import importlib
import json
import os
import shlex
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
INSIM_PORT = 29999
LAUNCH = [*shlex.split(os.environ.get("LFSTWEAK_LAUNCH") or "blacksail run Lfs LFS --"), f"/insim={INSIM_PORT}"]
EXE_NAME = "LFS.exe"
OUTSIM_PORT = 30001
HTTP_PORT = 8099  # tweak UI, http://127.0.0.1:8099/
KEEPALIVE = bytes([1, 3, 0, 0])  # IS_TINY / TINY_NONE (Size byte = bytes / 4)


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
        self.insim = None  # TCP socket to LFS InSim, see insim_connect
        self.insim_in = collections.deque(maxlen=20000)  # (time, packet bytes), consumed by cmds.py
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

    def insim_connect(self, port=INSIM_PORT):
        """Open the InSim TCP link. Only framing and keep-alives live here; packets are
        built and parsed in cmds.py."""
        if self.insim:
            return False
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.settimeout(None)
        self.insim = sock
        self.insim_in.clear()
        threading.Thread(target=self._insim_reader, args=(sock,), daemon=True).start()
        log("insim connected on", port)
        return True

    def insim_send(self, data):
        if not self.insim:
            raise RuntimeError("InSim not connected (run 'insim')")
        self.insim.sendall(data)

    def _insim_reader(self, sock):
        buf = b""
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while buf and len(buf) >= buf[0] * 4:
                    n = buf[0] * 4
                    if n == 0:
                        raise ValueError("zero-size InSim packet")
                    pkt, buf = buf[:n], buf[n:]
                    if pkt == KEEPALIVE:
                        sock.sendall(KEEPALIVE)
                    else:
                        self.insim_in.append((time.time(), pkt))
        except Exception as e:
            log("insim reader:", repr(e))
        finally:
            if self.insim is sock:
                self.insim = None
            sock.close()
            log("insim disconnected")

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


RELOADED = ["insim", "tweaks", "cmds", "app"]  # hot-reloaded modules, dependencies first; last = entry
_mods = {"mods": None, "mtimes": None}


def cmds():
    """The entry module (app: handle, tick, http), reloaded with its helpers whenever one changes."""
    mt = [os.path.getmtime(os.path.join(HERE, n + ".py")) for n in RELOADED]
    if _mods["mods"] is None:
        _mods["mods"] = [importlib.import_module(n) for n in RELOADED]
    elif mt != _mods["mtimes"]:
        _mods["mods"] = [importlib.reload(m) for m in _mods["mods"]]
        log("reloaded", ", ".join(RELOADED))
    _mods["mtimes"] = mt
    return _mods["mods"][-1]


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline()
        if not line.strip():
            return  # a liveness probe (connect and close)
        req = json.loads(line)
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


class WebHandler(http.server.BaseHTTPRequestHandler):
    """Everything is answered by cmds.http(core, method, path, body) -> (status, type, bytes)."""

    def _serve(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        try:
            status, ctype, data = cmds().http(self.server.core, method, self.path, body)
        except Exception as e:
            import traceback
            log(traceback.format_exc())
            status, ctype, data = 500, "application/json", json.dumps({"error": repr(e)}).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        # Browsers send Origin with every POST: refuse other websites, only the tweak page may post
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{HTTP_PORT}", f"http://localhost:{HTTP_PORT}"):
            self.send_error(403)
            return
        self._serve("POST")

    def log_message(self, *a):
        pass


def ticker(core):
    """Calls cmds.tick(core) twice a second: InSim upkeep, watching for car rebuilds, profiles."""
    while True:
        time.sleep(0.5)
        try:
            with core.lock:
                fn = getattr(cmds(), "tick", None)
                if fn:
                    fn(core)
        except Exception:
            import traceback
            msg = traceback.format_exc()
            if msg != getattr(core, "_last_tick_err", None):
                log(msg)
                core._last_tick_err = msg


def lfs_watcher(core, srv):
    """Stop the daemon once the LFS it launched has gone (quitting LFS quits lfstweak)."""
    seen = False
    gone_since = None
    while True:
        time.sleep(2)
        pid = find_lfs_pid()
        if pid:
            seen, gone_since = True, None
        elif seen:
            gone_since = gone_since or time.time()
            if time.time() - gone_since > 6:
                log("LFS has exited; stopping")
                srv.shutdown()
                return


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
    web = http.server.ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), WebHandler)
    web.daemon_threads = True
    web.core = core
    threading.Thread(target=web.serve_forever, daemon=True).start()
    threading.Thread(target=ticker, args=(core,), daemon=True).start()
    if not no_launch:
        threading.Thread(target=lfs_watcher, args=(core, srv), daemon=True).start()
    log("serving on", SOCK)
    print("lfstweak daemon serving on", SOCK, "- tweak UI at", f"http://127.0.0.1:{HTTP_PORT}/", flush=True)
    try:
        srv.serve_forever()
    finally:
        os.unlink(SOCK)


def daemon_alive():
    try:
        socket.socket(socket.AF_UNIX).connect(SOCK)
        return True
    except OSError:
        return False


def notify(msg):
    print(msg)
    try:
        subprocess.run(["notify-send", "lfstweak", msg], timeout=5)
    except Exception:
        pass


def start(browser=True):
    """Start the daemon (which launches LFS) detached, then open the tweak UI."""
    url = f"http://127.0.0.1:{HTTP_PORT}/"
    if daemon_alive() and not find_lfs_pid():
        # LFS was just closed and the old daemon is about to stop (it waits a few seconds): let it
        # finish, then start fresh
        for _ in range(150):
            time.sleep(0.1)
            if not daemon_alive():
                break
        else:
            notify("an old lfstweak is still running without LFS; stop it and try again")
            return 1
    if not daemon_alive():
        if find_lfs_pid():
            notify("LFS is already running. Quit it first: lfstweak has to start LFS itself.")
            return 1
        out = open(os.path.join(HERE, "daemon.out"), "ab")
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "daemon"], stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, start_new_session=True, cwd=HERE)
        for _ in range(100):
            time.sleep(0.1)
            if daemon_alive():
                break
        else:
            notify("lfstweak daemon did not start; see daemon.out")
            return 1
    if browser:
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("tweak UI:", url)
    return 0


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
    elif sys.argv[1:2] == ["start"]:
        sys.exit(start(browser="--no-browser" not in sys.argv))
    else:
        sys.exit(client(sys.argv[1:]))
