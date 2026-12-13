#!/usr/bin/env python3
"""Host-side (PC) auto-injector for the a5000 mod loader -- an OUT-OF-BAND tool.

The field a5000 always warm-resumes from a factory WBI snapshot on a full power-off
(lever/battery), which clears the live RAM injection, and /sbin/init never re-runs -- so there
is no on-device autostart (see ../../../docs/a5000/SD_LOADER_PORT.md). This watcher re-injects
mods_loader.so into the running im.elf whenever the camera is reachable and NOT already
injected, driving the same steps by hand as the on-camera ModInject app (../modinject_app).

SD-card files persist across warm-resume; only the tmpfs copy of the injector and the RAM
injection are lost, so the per-boot work is just: copy A5KINJ (the card's FUSE mount is noexec)
to tmpfs + chmod +x, then run it against im.elf, pointing dlopen at LOADER.SO still on the card.
No ftp/staging is needed once the card holds /MODS. A short power-SAVE sleep keeps DDR in
self-refresh, so the injection survives it; the watcher sees LOADER.SO still mapped and does NOT
re-inject (idempotent).

TRANSPORT IS THE USER'S, NOT THE REPOSITORY'S. This talks to an unauthenticated root shell the
user has exposed on the camera (telnet :23), the same out-of-band access used to bring the
loader up by hand. The repository ships no camera transport of its own and does not register the
a5000 as a Mod Manager target (docs/a5000/SD_LOADER_PORT.md s3); this script is a convenience
wrapper around access the user already has, kept here only because it is a5000-specific. For a
no-PC path, prefer the on-camera ModInject app.

Usage:
    a5k_autoinject.py --host 192.168.0.10            # watch and re-inject across power cycles
    a5k_autoinject.py --host 192.168.0.10 --once     # one check (for a cron/launchd job)

Needs Python's telnetlib (standard library through 3.12; removed in 3.13 -- run on 3.12 or
earlier, or provide a telnetlib shim). The camera shell is reached read-only except for the
tmpfs copy and the injection itself.
"""
import argparse
import socket
import sys
import time

try:
    import telnetlib
except ImportError as _e:  # Python 3.13+ removed telnetlib
    telnetlib = None
    _telnetlib_err = _e

PROMPT = b"/ # "
DEFAULT_PORT = 23
DEFAULT_MODS = "/android/mnt/sdcard/MODS"
DEFAULT_TMPFS = "/android/a5k"
DEFAULT_OFFSETS = "c37cd 98fc0 52f1"   # FW 1.10 st_values: __libc_dlopen_mode / mmap / pthread_create


def log(msg):
    print(time.strftime("%H:%M:%S "), msg, flush=True)


class Camera:
    def __init__(self, host, port, mods, tmpfs, offsets):
        self.host = host
        self.port = port
        self.mods = mods.rstrip("/")
        self.tmpfs = tmpfs.rstrip("/")
        self.offsets = offsets
        self.inj_sd = self.mods + "/A5KINJ"
        self.inj_tmp = self.tmpfs + "/inj"
        self.loader = self.mods + "/LOADER.SO"

    def reachable(self):
        try:
            socket.create_connection((self.host, self.port), timeout=4).close()
            return True
        except OSError:
            return False

    def sh(self, cmds, timeout=40):
        tn = telnetlib.Telnet(self.host, self.port, timeout=8)
        try:
            tn.read_until(PROMPT, timeout=8)
            out = []
            for c in cmds:
                tn.write(c.encode() + b"\n")
                out.append(tn.read_until(PROMPT, timeout=timeout).decode(errors="replace"))
            return out
        finally:
            tn.close()

    def im_pid(self):
        for tok in self.sh(["busybox pidof im.elf"])[0].split():
            if tok.isdigit():
                return tok
        return None

    def is_injected(self, pid):
        for ln in self.sh(["busybox grep -c LOADER.SO /proc/%s/maps" % pid])[0].splitlines():
            ln = ln.strip()
            if ln.isdigit():
                return int(ln) > 0
        return False

    def inject(self, pid):
        cmds = [
            "ls %s >/dev/null 2>&1 && echo SD_OK || echo SD_MISSING" % self.inj_sd,
            "busybox mkdir -p %s" % self.tmpfs,
            "busybox cp %s %s && chmod 755 %s && echo CP_OK" % (self.inj_sd, self.inj_tmp, self.inj_tmp),
            "%s %s %s %s" % (self.inj_tmp, pid, self.loader, self.offsets),
            "echo MAPS=$(busybox grep -c LOADER.SO /proc/%s/maps)" % pid,
            "echo STATE=$(busybox cut -d' ' -f3 /proc/%s/stat)" % pid,
        ]
        return "".join(self.sh(cmds, timeout=60))


def inject_once(cam):
    """One pass. Returns 'injected', 'already', 'down', 'no_im', 'no_payload' or 'failed'."""
    if not cam.reachable():
        return "down"
    pid = cam.im_pid()
    if not pid:
        return "no_im"
    if cam.is_injected(pid):
        log("im.elf pid=%s already has LOADER.SO -- holding" % pid)
        return "already"
    log("im.elf pid=%s not injected -> injecting from the SD card" % pid)
    out = cam.inject(pid)
    if "SD_MISSING" in out:
        log("!! %s missing -- stage /MODS on the card first" % cam.inj_sd)
        return "no_payload"
    maps = next((l for l in out.splitlines() if l.startswith("MAPS=")), "MAPS=?")
    st = next((l for l in out.splitlines() if l.startswith("STATE=")), "STATE=?")
    ok = maps != "MAPS=0" and not maps.endswith("?")
    log("inject %s (%s %s)" % ("OK" if ok else "FAILED -- check offsets/pid", maps, st))
    return "injected" if ok else "failed"


def watch(cam, poll_down, poll_injected):
    log("a5k autoinject watcher -> %s:%d (Ctrl-C to stop)" % (cam.host, cam.port))
    state = None
    while True:
        try:
            result = inject_once(cam)
            if result == "down":
                if state != "down":
                    log("camera down / telnet unreachable -- waiting")
                state = "down"
                time.sleep(poll_down)
            elif result == "no_im":
                log("telnet up but im.elf not found yet")
                time.sleep(poll_down)
            elif result == "already":
                state = "injected"
                time.sleep(poll_injected)
            elif result == "injected":
                state = "injected"
                time.sleep(3)
            else:  # no_payload / failed
                state = "down"
                time.sleep(poll_down)
        except KeyboardInterrupt:
            log("stopped")
            return 0
        except (OSError, EOFError) as e:
            log("telnet error: %s -- retrying" % e)
            state = "down"
            time.sleep(poll_down)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Host-side auto-injector for the a5000 mod loader (out-of-band).")
    ap.add_argument("--host", required=True, help="camera IP with an exposed root telnet shell")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="telnet port (default 23)")
    ap.add_argument("--mods-dir", default=DEFAULT_MODS, help="card MODS dir (default %s)" % DEFAULT_MODS)
    ap.add_argument("--tmpfs", default=DEFAULT_TMPFS, help="tmpfs dir for the exec copy (default %s)" % DEFAULT_TMPFS)
    ap.add_argument("--offsets", default=DEFAULT_OFFSETS, help="dlopen mmap pthread_create st_values (default FW 1.10)")
    ap.add_argument("--once", action="store_true", help="one check and exit (for a cron/launchd job)")
    ap.add_argument("--poll-down", type=int, default=5, help="seconds between polls while the camera is down")
    ap.add_argument("--poll-injected", type=int, default=20, help="seconds between checks once injected")
    args = ap.parse_args(argv)

    if telnetlib is None:
        sys.stderr.write("error: telnetlib is unavailable (%s). Run on Python 3.12 or earlier, or\n"
                         "provide a telnetlib shim.\n" % _telnetlib_err)
        return 2

    cam = Camera(args.host, args.port, args.mods_dir, args.tmpfs, args.offsets)
    if args.once:
        result = inject_once(cam)
        log("result: %s" % result)
        return 0 if result in ("injected", "already") else 1
    return watch(cam, args.poll_down, args.poll_injected)


if __name__ == "__main__":
    sys.exit(main())
