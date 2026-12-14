"""Host side of the a5000 ext-cmd USB channel (``a5kusbx`` plug-in, ext-cmd ``0xA5``).

The camera-side plug-in (``mods/a5000/mod_manager/a5kusbx.c``, injected into ``im.elf`` by
``a5kinject2``) registers one Sony ext-cmd number with ``libInfraExtCmdSvc``.  While the camera
stays in its stock MTP/PTP USB mode, the host drives it with the two Sony vendor PTP operations
``0x9280 SonyDiExtCmd_write`` and ``0x9281 SonyDiExtCmd_read`` -- the same wire format as
Sony-PMCA-RE ``sendSonyExtCommand``.  Nothing is written to flash; without the plug-in loaded the
command number does not exist (the camera answers ``0x2006`` and stays fully stock).

RE / rationale: ``sony-a5000-custom-firmware/docs/RE/usb/0001. custom-usb-protocol-registration.md``.

This module is the reusable transport the a5000 Mod Manager is built on.  It has no hardware
dependency at import time: :class:`PyusbCable` imports ``pyusb`` lazily and :class:`A5kuCable`
only needs the stdlib, so the engine and its tests load on any machine.  :class:`FakeCable` is an
in-memory camera used by the hermetic tests (AGENTS.md: default tests take no live USB/camera).

Wire format inside the ext-cmd buffers ("A5KX"):

    request  : u32 magic 'A5KX', u16 op, u16 flags, u32 seq, u32 len, <len bytes>
    response : u32 magic 'A5KX', u16 op, s16 status, u32 seq, u32 len, <len bytes>
    ops      : 1 PING (echo + identity), 2 READ (u32 off, u32 max, path\\0),
               3 EXEC (cmd\\0; only when /android/a5k/usbx.exec exists), 4 INFO (counters)
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import socket
import struct
import threading
import time
from typing import Protocol

EXT_CMD = 0xA5
MAGIC = 0x584B3541  # 'A5KX' little-endian
OP_PING, OP_READ, OP_EXEC, OP_INFO, OP_WRITE = 1, 2, 3, 4, 5
PTP_RC_OK, PTP_RC_BUSY, PTP_RC_UNSUPPORTED = 0x2001, 0x2019, 0x2006
SONY_VID = 0x054C

#: ext-cmd / MSC transport caps one transfer at 64 KiB; keep READ chunks just under it.
MAX_CHUNK = 0xFFF0
#: ``do_exec`` in a5kusbx.c reads the command into a 1024-byte buffer.
EXEC_CMD_LIMIT = 1024

_REQ_HDR = struct.Struct("<IHHII")
_RESP_HDR = struct.Struct("<IHhII")


class ExtCmdError(RuntimeError):
    """A transport or protocol error on the ext-cmd channel."""


class ChannelNotAttached(ExtCmdError):
    """The vendor op returned ``0x2006``: the a5kusbx plug-in is not loaded/attached.

    The camera is in stock MTP mode but nothing owns ext-cmd ``0xA5`` -- the plug-in has not been
    injected into ``im.elf`` yet, or it attached after the USB session was activated (re-plug).
    """


class ExecDisabled(ExtCmdError):
    """``EXEC`` was refused: the camera has no ``/android/a5k/usbx.exec`` opt-in flag."""


class Cable(Protocol):
    """A plugged USB cable exposing one bulk pipe pair plus identity, as the PTP layer needs."""

    vid: int
    pid: int
    ep_out: int
    ep_in: int

    def write(self, data: bytes) -> None: ...

    def read(self, n: int) -> bytes: ...


# --------------------------------------------------------------------------- transports
class A5kuCable:
    """Minimal A5KU client -- the emulator's virtual cable (``-M usb-socket=HOST:PORT``).

    One TCP connection is one cable plug.  A plug that arrives while the camera is still tearing
    down the previous session can be missed (no gadget / NODEV); this re-plugs until enumeration
    succeeds, exactly as ``a5k_usbx.py`` does.
    """

    HDR = struct.Struct("<HBBIII")
    T_HELLO, T_RESET, T_CONTROL, T_OUT, T_IN = 1, 2, 3, 4, 5
    T_EVENT = 0x90

    def __init__(self, addr: str, attach_wait: float = 240.0, replug_every: float = 25.0):
        host, _, port = addr.rpartition(":")
        self.addr = (host or "127.0.0.1", int(port))
        end = time.time() + attach_wait
        while True:
            self._plug()
            if self._wait_and_enumerate(min(end, time.time() + replug_every)):
                return
            self._unplug()
            if time.time() > end:
                raise ExtCmdError("camera did not bring up its USB gadget")
            time.sleep(2)

    def _plug(self) -> None:
        self.s = socket.create_connection(self.addr, timeout=5)
        self.s.settimeout(None)
        self.cv = threading.Condition()
        self.pending: dict[int, tuple[int, bytes] | None] = {}
        self.next_id, self.attached, self.closed = 1, False, False
        threading.Thread(target=self._reader, daemon=True).start()
        _st, d = self._req(self.T_HELLO, 0, struct.pack("<I", 1), 0, 10)
        self.attached = bool(struct.unpack_from("<IIII", d)[1])

    def _unplug(self) -> None:
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()

    close = _unplug

    def _wait_and_enumerate(self, until: float) -> bool:
        while time.time() < until:
            with self.cv:
                while not self.attached and time.time() < until:
                    self.cv.wait(1)
            if not self.attached:
                return False
            try:
                self._enumerate()
                return True
            except IOError:
                time.sleep(1)
        return False

    def _recv(self, n: int) -> bytes:
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError
            b += c
        return b

    def _reader(self) -> None:
        try:
            while True:
                _magic, typ, _ep, rid, ln, arg = self.HDR.unpack(self._recv(self.HDR.size))
                data = self._recv(ln) if ln else b""
                with self.cv:
                    if typ == self.T_EVENT:
                        self.attached = arg == 1
                    elif rid in self.pending:
                        self.pending[rid] = (arg, data)
                    self.cv.notify_all()
        except (EOFError, OSError):
            with self.cv:
                self.closed = True
                self.cv.notify_all()

    def _req(self, typ: int, ep: int, payload: bytes = b"", arg: int = 0, timeout: float = 30.0):
        with self.cv:
            rid = self.next_id
            self.next_id += 1
            self.pending[rid] = None
        self.s.sendall(self.HDR.pack(0x5541, typ, ep, rid, len(payload), arg) + payload)
        end = time.time() + timeout
        with self.cv:
            while self.pending[rid] is None and not self.closed and time.time() < end:
                self.cv.wait(end - time.time())
            r = self.pending.pop(rid)
        if r is None:
            raise IOError("A5KU request timed out / connection closed")
        return r

    def control(self, rt: int, req: int, val: int, idx: int, data: bytes = b"", length=None) -> bytes:
        length = len(data) if length is None else length
        st, d = self._req(
            self.T_CONTROL, 0,
            struct.pack("<BBHHH", rt, req, val, idx, length) + (b"" if rt & 0x80 else data),
        )
        if st:
            raise IOError("control %02x %02x status %d" % (rt, req, st))
        return d

    def _enumerate(self) -> None:
        self._req(self.T_RESET, 0)
        dev = self.control(0x80, 6, 0x100, 0, length=18)
        self.vid, self.pid = struct.unpack_from("<HH", dev, 8)
        self.control(0x00, 5, 1, 0)
        total = struct.unpack_from("<H", self.control(0x80, 6, 0x200, 0, length=9), 2)[0]
        cfg = self.control(0x80, 6, 0x200, 0, length=total)
        self.ep_out = self.ep_in = None
        off = 0
        while off + 2 <= len(cfg):
            ln, t = cfg[off], cfg[off + 1]
            if ln < 2:
                break
            if t == 4:
                self.if_class = cfg[off + 5]
            if t == 5 and cfg[off + 3] & 3 == 2:  # bulk
                if cfg[off + 2] & 0x80:
                    self.ep_in = self.ep_in or cfg[off + 2]
                else:
                    self.ep_out = self.ep_out or cfg[off + 2]
            off += ln
        self.control(0x00, 9, cfg[5], 0)

    def write(self, data: bytes) -> None:
        st, _ = self._req(self.T_OUT, self.ep_out, bytes(data))
        if st:
            raise IOError("bulk OUT status %d" % st)

    def read(self, n: int) -> bytes:
        st, d = self._req(self.T_IN, self.ep_in, b"", n)
        if st:
            raise IOError("bulk IN status %d" % st)
        return d


class PyusbCable:
    """A real camera in MTP/PTP mode, through ``pyusb``/libusb.

    On Linux the kernel must not hold the interface (stop ``gvfs``/``gphoto2`` first); on macOS
    Image Capture / PTPCamera must release the device; on Windows the device needs WinUSB/libusbK.
    """

    def __init__(self):
        import usb.core
        import usb.util

        # Prefer a system libusb, but fall back to the one bundled by ``libusb-package`` -- on
        # macOS without Homebrew (and other hosts with no system libusb) that wheel is the only
        # backend, and pip can install it without native tooling.
        backend = None
        try:
            import libusb_package

            backend = libusb_package.get_libusb1_backend()
        except Exception:
            backend = None
        self._backend = backend

        dev = usb.core.find(
            idVendor=SONY_VID,
            custom_match=lambda d: any(i.bInterfaceClass == 6 for c in d for i in c),
            backend=backend,
        )
        if dev is None:
            raise ExtCmdError("no Sony camera in MTP/PTP mode found")
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except (NotImplementedError, usb.core.USBError):
            pass
        intf = dev.get_active_configuration()[(0, 0)]
        self._dev, self.vid, self.pid, self.if_class = dev, dev.idVendor, dev.idProduct, 6
        self.ep_out = usb.util.find_descriptor(
            intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
            and e.bmAttributes & 3 == 2,
        ).bEndpointAddress
        self.ep_in = usb.util.find_descriptor(
            intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
            and e.bmAttributes & 3 == 2,
        ).bEndpointAddress
        self._claim()

    def _claim(self) -> None:
        """Claim interface 0, winning it from macOS Image Capture if necessary.

        On macOS the system grabs every PTP camera (``ptpcamerad``/``icdd``/
        ``ImageCaptureExtension``), so a plain claim fails with EACCES and the launchd agents
        cannot be disabled under SIP.  The one thing that works is to kill the grabbers and claim
        in the gap before launchd respawns them; once we hold the interface they cannot re-grab it.
        This needs root, so the CLI is run with ``sudo`` on macOS.  Harmless elsewhere (the first
        claim succeeds and the fallback never runs).
        """
        import os
        import sys
        import time
        import usb.util

        try:
            usb.util.claim_interface(self._dev, 0)
            return
        except usb.core.USBError:
            if sys.platform != "darwin":
                raise
        grabbers = "ptpcamerad icdd ImageCaptureExtension mscamerad-xpc mscamerad"
        for _ in range(80):
            os.system("killall -9 %s 2>/dev/null" % grabbers)
            try:
                usb.util.claim_interface(self._dev, 0)
                return
            except usb.core.USBError:
                time.sleep(0.1)
        raise ExtCmdError(
            "could not claim the camera interface on macOS -- Image Capture keeps re-grabbing it; "
            "run with sudo, or use a Linux host"
        )

    def write(self, data: bytes) -> None:
        self._dev.write(self.ep_out, data, 30000)

    def read(self, n: int) -> bytes:
        return bytes(self._dev.read(self.ep_in, n, 30000))

    def close(self) -> None:
        import usb.util

        try:
            usb.util.release_interface(self._dev, 0)
        except Exception:
            pass
        usb.util.dispose_resources(self._dev)


# --------------------------------------------------------------------------- PTP
class Ptp:
    """The slice of PTP the ext-cmd channel needs: open a session and the two vendor ops."""

    HDR = struct.Struct("<IHHI")

    def __init__(self, cable: Cable):
        self.c, self.tid = cable, 0

    def _cmd(self, code: int, params=()) -> None:
        self.tid += 1
        p = b"".join(struct.pack("<I", x) for x in params)
        self.c.write(self.HDR.pack(12 + len(p), 1, code, self.tid) + p)

    def _container(self):
        d = self.c.read(512)
        while not d:
            d = self.c.read(512)
        size, typ, code, _tid = self.HDR.unpack_from(d)
        while len(d) < size:
            d += self.c.read(size - len(d))
        return typ, code, d[12:size]

    def _response(self) -> int:
        typ, code, _ = self._container()
        if typ != 3:
            raise ExtCmdError("expected a response container, got type %d" % typ)
        return code

    def command(self, code: int, params=()) -> int:
        self._cmd(code, params)
        return self._response()

    def write(self, code: int, params, data: bytes) -> int:
        self._cmd(code, params)
        self.c.write(self.HDR.pack(12 + len(data), 2, code, self.tid) + data)
        return self._response()

    def read(self, code: int, params=()):
        self._cmd(code, params)
        typ, rc, data = self._container()
        if typ == 3:  # no data phase (error)
            return rc, b""
        return self._response(), data

    def open_session(self, sid: int = 1) -> int:
        return self.command(0x1002, [sid])

    def device_info(self):
        return self.read(0x1001)


# --------------------------------------------------------------------------- A5KX channel
@dataclass
class CameraInfo:
    """What :meth:`ExtCmdChannel.info` / :meth:`ping` report about the live plug-in."""

    pid: int = 0
    attached: bool = False
    attach_count: int = 0
    start_count: int = 0
    req_count: int = 0
    raw: str = ""


class ExtCmdChannel:
    """High-level A5KX client over a plugged :class:`Cable`.

    Opens a PTP session on construction, then exposes ping/info/read/exec and file helpers built
    on them.  ``exec`` needs the camera's ``/android/a5k/usbx.exec`` opt-in; :meth:`write_bytes`
    and the filesystem helpers are built on ``exec`` and therefore share that requirement.
    """

    def __init__(self, cable: Cable, *, open_session: bool = True, retries: int = 200,
                 retry_delay: float = 0.05):
        self.cable = cable
        self.ptp = Ptp(cable)
        self.retries, self.retry_delay = retries, retry_delay
        self._exec_ok: bool | None = None
        self._b64_decode: str | None = None
        self._bb: str | None = None
        self._has_write: bool | None = None
        if open_session:
            self.ptp.open_session(1)

    # -- raw vendor-op exchange --------------------------------------------
    def _ext_command(self, payload: bytes) -> bytes:
        rc = PTP_RC_BUSY
        for _ in range(self.retries):
            rc = self.ptp.write(0x9280, [EXT_CMD], payload)
            if rc != PTP_RC_BUSY:
                break
            time.sleep(self.retry_delay)
        if rc == PTP_RC_UNSUPPORTED:
            raise ChannelNotAttached(
                "0x9280 [0x%X] -> 0x2006: a5kusbx.so is not loaded/attached in im.elf" % EXT_CMD
            )
        if rc != PTP_RC_OK:
            raise ExtCmdError("0x9280 SonyDiExtCmd_write [0x%X] -> 0x%04x" % (EXT_CMD, rc))
        data = b""
        rc = PTP_RC_BUSY
        for _ in range(self.retries):
            rc, data = self.ptp.read(0x9281, [EXT_CMD])
            if rc != PTP_RC_BUSY:
                break
            time.sleep(self.retry_delay)
        if rc == PTP_RC_UNSUPPORTED:
            raise ChannelNotAttached("0x9281 [0x%X] -> 0x2006" % EXT_CMD)
        if rc != PTP_RC_OK:
            raise ExtCmdError("0x9281 SonyDiExtCmd_read [0x%X] -> 0x%04x" % (EXT_CMD, rc))
        return data

    _seq = 0

    def _a5kx(self, op: int, body: bytes = b"") -> tuple[int, bytes]:
        self._seq += 1
        seq = self._seq
        resp = self._ext_command(_REQ_HDR.pack(MAGIC, op, 0, seq, len(body)) + body)
        if len(resp) < 16:
            raise ExtCmdError("short A5KX response (%d bytes)" % len(resp))
        magic, rop, status, rseq, ln = _RESP_HDR.unpack_from(resp)
        if magic != MAGIC:
            raise ExtCmdError("bad A5KX magic 0x%08x" % magic)
        if rseq != seq:
            raise ExtCmdError("A5KX seq mismatch: sent %d got %d" % (seq, rseq))
        if rop != op:
            raise ExtCmdError("A5KX op mismatch: sent %d got %d" % (op, rop))
        return status, resp[16:16 + ln]

    # -- primitive ops ------------------------------------------------------
    def ping(self, text: str = "") -> str:
        st, data = self._a5kx(OP_PING, text.encode())
        if st:
            raise ExtCmdError("PING status %d" % st)
        return data.decode(errors="replace")

    def info(self) -> CameraInfo:
        st, data = self._a5kx(OP_INFO)
        if st:
            raise ExtCmdError("INFO status %d" % st)
        raw = data.decode(errors="replace")
        fields = dict(
            tok.split("=", 1) for tok in raw.split() if "=" in tok
        )
        return CameraInfo(
            pid=_int(fields.get("pid")) or _probe_pid(self),
            attached=fields.get("attached") not in (None, "0"),
            attach_count=_int(fields.get("attach")),
            start_count=_int(fields.get("start")),
            req_count=_int(fields.get("req")),
            raw=raw,
        )

    def read(self, path: str, offset: int = 0, maxlen: int = MAX_CHUNK) -> tuple[int, bytes]:
        """One READ transaction: returns ``(status, chunk)``.  ``status`` is ``-errno`` on error."""
        if maxlen > MAX_CHUNK:
            maxlen = MAX_CHUNK
        return self._a5kx(OP_READ, struct.pack("<II", offset, maxlen) + path.encode() + b"\0")

    def write(self, path: str, data: bytes, offset: int = 0, *, truncate: bool = False) -> tuple[int, bytes]:
        """One WRITE transaction (native A5KX op 5): returns ``(status, resp)``.

        The body is length-delimited, so ``data`` is binary-safe -- the camera's BusyBox has no
        ``base64`` or ``printf`` applet, and the EXEC channel cannot carry NUL bytes, so this is the
        only reliable way to push binary files over the channel.  ``status`` is ``-errno`` on error,
        or ``-38`` when the plug-in predates the WRITE op.
        """
        flags = 1 if truncate else 0
        return self._a5kx(OP_WRITE, struct.pack("<II", offset, flags) + path.encode() + b"\0" + data)

    def _plugin_has_write(self) -> bool:
        if self._has_write is None:
            probe = "/android/a5k/.a5kx_wtest"
            st, _ = self.write(probe, b"", truncate=True)
            self._has_write = st != -38
            if self._has_write:
                try:
                    self.remove(probe)
                except Exception:
                    pass
        return self._has_write

    def read_file(self, path: str, *, limit: int | None = None) -> bytes:
        out = bytearray()
        off = 0
        while True:
            st, chunk = self.read(path, off, MAX_CHUNK)
            if st:
                raise ExtCmdError("READ %s -> status %d (errno %d)" % (path, st, -st))
            out += chunk
            off += len(chunk)
            if len(chunk) < MAX_CHUNK:
                break
            if limit is not None and len(out) >= limit:
                break
        return bytes(out)

    def exec(self, command: str) -> str:
        """Run ``command`` via ``sh -c`` as root inside ``im.elf`` (needs ``usbx.exec``)."""
        st, data = self._a5kx(OP_EXEC, command.encode())
        if st:
            raise ExecDisabled(
                "EXEC refused (status %d): create /android/a5k/usbx.exec on the camera to enable it" % st
            )
        return data.decode(errors="replace")

    # -- filesystem helpers (built on exec) --------------------------------
    @property
    def exec_available(self) -> bool:
        if self._exec_ok is None:
            try:
                self.exec(":")
                self._exec_ok = True
            except ExecDisabled:
                self._exec_ok = False
        return self._exec_ok

    @property
    def bb(self) -> str:
        """Prefix for BusyBox applets: ``'busybox '`` when needed, else ``''``.

        The camera's ``sh`` (BusyBox ash) provides ``echo``, ``[`` and ``:`` as builtins, but
        applets such as ``md5sum``, ``grep``, ``base64`` and ``pidof`` are only reachable as
        ``busybox <applet>`` (no PATH symlinks, no standalone-shell applet lookup).  Everything the
        helpers shell out to goes through this prefix so it works on the real device.
        """
        if self._bb is None:
            try:
                ok = self.exec("busybox true >/dev/null 2>&1 && echo Y").strip().endswith("Y")
            except ExecDisabled:
                ok = False
            self._bb = "busybox " if ok else ""
        return self._bb

    def exists(self, path: str) -> bool:
        return self.exec("[ -e %s ] && echo Y || echo N" % _shquote(path)).strip().endswith("Y")

    def md5(self, path: str) -> str | None:
        out = self.exec("%smd5sum %s 2>/dev/null" % (self.bb, _shquote(path))).strip()
        return out.split()[0] if out and out.split() else None

    def remove(self, path: str) -> None:
        self.exec("%srm -f %s" % (self.bb, _shquote(path)))

    def touch(self, path: str) -> None:
        parent = path.rsplit("/", 1)[0] if "/" in path else "."
        self.exec("%smkdir -p %s 2>/dev/null; : > %s" % (self.bb, _shquote(parent), _shquote(path)))

    def mkdir(self, path: str) -> None:
        self.exec("%smkdir -p %s" % (self.bb, _shquote(path)))

    def _b64_decoder(self) -> str:
        """The command that decodes base64 on stdin, or '' if the camera has none."""
        if self._b64_decode is None:
            try:
                ok = self.exec("%sbase64 -d </dev/null >/dev/null 2>&1 && echo Y" % self.bb).strip().endswith("Y")
            except ExecDisabled:
                ok = False
            self._b64_decode = ("%sbase64 -d" % self.bb) if ok else ""
        return self._b64_decode

    def write_bytes(self, path: str, data: bytes, *, verify: bool = True) -> None:
        """Push ``data`` to ``path`` on the camera.

        Prefers the native binary-safe WRITE op.  Falls back to a base64-over-EXEC path only for a
        legacy plug-in that lacks WRITE -- and that fallback needs a ``base64`` applet the camera's
        BusyBox may not have, so it can legitimately fail where native WRITE would not.  When
        ``verify`` is set and ``md5sum`` is present, the written file's digest is checked.
        """
        if self._plugin_has_write():
            chunk = max(1024, MAX_CHUNK - len(path.encode()) - 32)
            off = 0
            # one truncating write (empty or first chunk), then append the rest.
            self._do_write(path, data[:chunk], 0, truncate=True)
            off = min(chunk, len(data))
            while off < len(data):
                part = data[off:off + chunk]
                self._do_write(path, part, off, truncate=False)
                off += len(part)
        else:
            parent = path.rsplit("/", 1)[0] if "/" in path else "."
            self.exec("%smkdir -p %s 2>/dev/null; : > %s" % (self.bb, _shquote(parent), _shquote(path)))
            dec = self._b64_decoder()
            if not dec:
                raise ExtCmdError("camera has no WRITE op and no base64 decoder; cannot write %s" % path)
            q = _shquote(path)
            raw_per_chunk = max(48, ((EXEC_CMD_LIMIT - len(q) - len(dec) - 16) * 3 // 4) & ~0x3)
            for i in range(0, len(data), raw_per_chunk):
                b64 = base64.b64encode(data[i:i + raw_per_chunk]).decode("ascii")
                self.exec("echo %s | %s >> %s" % (b64, dec, q))
        if verify:
            want = hashlib.md5(data).hexdigest()
            got = self.md5(path)
            if got is not None and got != want:
                raise ExtCmdError("write_bytes %s: md5 mismatch (got %s want %s)" % (path, got, want))

    def _do_write(self, path: str, part: bytes, offset: int, *, truncate: bool) -> None:
        st, _ = self.write(path, part, offset, truncate=truncate)
        if st:
            raise ExtCmdError("WRITE %s off=%d -> status %d (errno %d)" % (path, offset, st, -st))


def _int(v) -> int:
    try:
        return int(str(v), 0)
    except (TypeError, ValueError):
        return 0


def _probe_pid(ch: "ExtCmdChannel") -> int:
    # The INFO string has no pid; PING carries one ("a5kusbx pid=NNN ...").
    try:
        for tok in ch.ping().split():
            if tok.startswith("pid="):
                return _int(tok[4:])
    except ExtCmdError:
        pass
    return 0


def _shquote(s: str) -> str:
    if s and all(c.isalnum() or c in "@%+=:,./-_" for c in s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


# --------------------------------------------------------------------------- open helpers
def open_channel(socket_addr: str | None = None, **kw) -> ExtCmdChannel:
    """Plug a cable (emulator A5KU socket when ``socket_addr`` is given, else a real camera) and
    return an opened :class:`ExtCmdChannel`."""
    cable: Cable = A5kuCable(socket_addr) if socket_addr else PyusbCable()
    return ExtCmdChannel(cable, **kw)
