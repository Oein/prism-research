"""In-memory a5000 camera for hermetic tests -- no live USB, no emulator.

:class:`FakeCable` is a faithful PTP + A5KX responder that :class:`~src.a5000.mod_manager.extcmd.
ExtCmdChannel` can drive unchanged: it parses the PTP command/data containers the host writes and
answers ``OpenSession``, ``GetDeviceInfo`` and the two Sony vendor ops ``0x9280``/``0x9281`` that
carry the A5KX payload.  The A5KX ops are served by :class:`FakeCamera`, which keeps a real
temporary directory as the camera filesystem so READ and the ``exec``-based file helpers exercise
real ``base64``/``md5sum``/``printf`` behaviour.
"""
from __future__ import annotations

import os
import struct
import subprocess
from collections import deque
from pathlib import Path

from .extcmd import MAGIC, OP_EXEC, OP_INFO, OP_PING, OP_READ, OP_WRITE, PTP_RC_OK, PTP_RC_UNSUPPORTED

_HDR = struct.Struct("<IHHI")
_REQ = struct.Struct("<IHHII")
_RESP = struct.Struct("<IHhII")


class FakeCamera:
    """The camera-side A5KX behaviour, backed by a real temp dir as the (virtual) filesystem.

    With ``chroot=True`` the absolute camera paths the Mod Manager uses (``/android/...``) are
    remapped into ``root`` so the ``exec``-based file helpers run against the temp dir, while the
    camera-only facts ``pidof im.elf``, ``/proc/<pid>/maps`` and the ``a5kinject2`` run are
    simulated (the host has no ``im.elf``).  Without it (the transport tests), paths pass through.
    """

    def __init__(self, root: Path, *, pid: int = 148, exec_enabled: bool = True,
                 attached: bool = True, chroot: bool = False):
        self.root = Path(root)
        self.pid = pid
        self.exec_enabled = exec_enabled
        self.attached = attached
        self.chroot = chroot
        self.im_pid = pid
        self.mapped: set[str] = set()   # sonames live-injected into im.elf
        self.attach_count = 1
        self.start_count = 1
        self.req_count = 0

    def handle(self, payload: bytes) -> bytes:
        _magic, op, _flags, seq, ln = _REQ.unpack_from(payload)
        body = payload[16:16 + ln]
        self.req_count += 1
        status, data = self._op(op, body)
        return _RESP.pack(MAGIC, op, status, seq, len(data)) + data

    def _remap(self, path: str) -> str:
        if self.chroot and path.startswith("/android"):
            return str(self.root) + path
        return path

    def _op(self, op: int, body: bytes):
        if op == OP_PING:
            ident = ("a5kusbx pid=%d cmd=0xa5 attach=%u start=%u echo="
                     % (self.pid, self.attach_count, self.start_count)).encode()
            return 0, ident + body
        if op == OP_INFO:
            s = ("attached=%d handle=001b3998 queue=005ae0e1 attach=%u start=%u req=%u final=0"
                 % (1 if self.attached else 0, self.attach_count, self.start_count, self.req_count))
            return 0, s.encode()
        if op == OP_READ:
            if len(body) < 9:
                return -22, b""
            off, mx = struct.unpack_from("<II", body)
            path = self._remap(body[8:].split(b"\0", 1)[0].decode())
            try:
                with open(path, "rb") as f:
                    f.seek(off)
                    return 0, f.read(mx)
            except FileNotFoundError:
                return -2, b""
            except OSError as e:
                return -(e.errno or 5), b""
        if op == OP_WRITE:
            if len(body) < 9:
                return -22, b""
            off, flags = struct.unpack_from("<II", body)
            rest = body[8:]
            nul = rest.find(b"\0")
            if nul < 0:
                return -22, b""
            path = self._remap(rest[:nul].decode())
            chunk = rest[nul + 1:]
            try:
                parent = os.path.dirname(path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                fl = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if (flags & 1) else 0)
                fd = os.open(path, fl, 0o644)
                try:
                    n = os.pwrite(fd, chunk, off)
                finally:
                    os.close(fd)
                return 0, b"%d" % n
            except OSError as e:
                return -(e.errno or 5), b""
        if op == OP_EXEC:
            if not self.exec_enabled:
                return -1, b""
            cmd = body.split(b"\0", 1)[0].decode()
            canned = self._intercept(cmd)
            if canned is not None:
                return 0, canned
            if self.chroot:
                cmd = cmd.replace("/android", str(self.root) + "/android")
            try:
                out = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, timeout=8)
                return 0, out.stdout + out.stderr
            except subprocess.TimeoutExpired:
                return 0, b"(timeout)"
        return -38, b""

    def _intercept(self, cmd: str) -> bytes | None:
        """Simulate camera-only facts; return canned stdout, or None to run on the host shell."""
        if "pidof im.elf" in cmd:
            return (b"%d\n" % self.im_pid) if self.im_pid else b"\n"
        if "/proc/" in cmd and "maps" in cmd:
            if "cat /proc" in cmd:
                return ("\n".join("b6f00000-b6f10000 r-xp /lib/%s" % n for n in sorted(self.mapped))
                        + "\n").encode()
            soname = next((t for t in cmd.split() if t.endswith(".SO")), "")
            return b"%d\n" % (1 if soname in self.mapped else 0)
        if cmd.lstrip().startswith("/android/a5k/A5KINJ "):  # a5kinject2 run: <inj> <pid> <so> <off>
            tokens = cmd.replace(";", " ").split()
            so = next((t for t in tokens if t.endswith(".SO")), "")
            if so:
                self.mapped.add(so.rsplit("/", 1)[-1])
            return b"result: loaded\nrc=0\n"
        return None


class FakeCable:
    """A PTP endpoint that answers the containers :class:`Ptp` writes, backed by a camera model."""

    vid = 0x054C
    pid = 0x08D3  # MTP identity
    ep_out = 0x02
    ep_in = 0x81
    if_class = 6

    def __init__(self, camera: FakeCamera):
        self.cam = camera
        # Each queued item is one bulk transfer (one PTP container).  A real cable returns one
        # transfer per read; the host's PTP reader relies on that, so read() never spans items.
        self._out: deque[bytes] = deque()
        self._pending_9280 = False

    # -- cable interface ----------------------------------------------------
    def write(self, data: bytes) -> None:
        size, typ, code, _tid = _HDR.unpack_from(data)
        if typ == 1:  # command container
            self._command(code, data[12:size])
        elif typ == 2:  # data container (host -> camera)
            self._data(code, data[12:size])

    def read(self, n: int) -> bytes:
        if not self._out:
            return b""
        blob = self._out[0]
        chunk, rest = blob[:n], blob[n:]
        if rest:
            self._out[0] = rest
        else:
            self._out.popleft()
        return chunk

    def close(self) -> None:  # pragma: no cover - parity with real cables
        pass

    # -- PTP responder ------------------------------------------------------
    def _respond(self, code: int) -> None:
        self._out.append(_HDR.pack(12, 3, code, 0))

    def _data_container(self, code: int, data: bytes) -> None:
        self._out.append(_HDR.pack(12 + len(data), 2, code, 0) + data)

    def _command(self, code: int, params: bytes) -> None:
        if code == 0x1002:  # OpenSession
            self._respond(PTP_RC_OK)
        elif code == 0x1001:  # GetDeviceInfo -- include the two vendor op codes
            info = b"\x00" * 10 + struct.pack("<2H", 0x9280, 0x9281) + b"ILCE-5000"
            self._data_container(0x1001, info)
            self._respond(PTP_RC_OK)
        elif code == 0x9280:  # SonyDiExtCmd_write: data phase follows
            if not self.cam.attached:
                self._respond(PTP_RC_UNSUPPORTED)
            else:
                self._pending_9280 = True
        elif code == 0x9281:  # SonyDiExtCmd_read: hand back the computed A5KX response
            if not self.cam.attached:
                self._respond(PTP_RC_UNSUPPORTED)
            else:
                self._data_container(0x9281, self._resp)
                self._respond(PTP_RC_OK)
        else:
            self._respond(PTP_RC_UNSUPPORTED)

    def _data(self, code: int, data: bytes) -> None:
        if code == 0x9280 and self._pending_9280:
            self._pending_9280 = False
            self._resp = self.cam.handle(data)
            self._respond(PTP_RC_OK)
