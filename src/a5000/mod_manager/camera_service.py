"""a5000 Mod Manager engine: status, bring-up and SD-mod management over the ext-cmd USB channel.

This is the a5000 counterpart of ``src/a6400/mod_manager/camera_service.py``.  The two cameras are
fundamentally different, so almost no logic is shared -- only the idea of a ``CameraService`` the
GUI calls:

* The BIONZ X (a6400) manager installs a *persistent* ``/etc/ld.so.preload`` loader to ``/setting``
  (NAND) over Senser/PMCA, so it auto-loads every cold boot.
* The a5000 warm-resumes from a factory snapshot and forbids NAND writes.  There is **no persistent
  install**: the loader (``mods/a5000/mods_loader``) is live-injected into the running ``im.elf``
  once per power-off, and every mod/marker/log lives on the removable SD card.  All of that is
  driven here over the stock-MTP ``a5kusbx`` ext-cmd channel (:mod:`.extcmd`).

Bring-up ("bootstrap"): the ext-cmd channel itself needs ``a5kusbx.so`` injected into ``im.elf``
first -- done on-camera by the ModInject app (``mods/a5000/modinject_app``) because warm-resume
rules out a PC-only inject.  Once the channel is up and its ``usbx.exec`` opt-in is set, this engine
pushes the injector + loader to the card/tmpfs and runs the live injection, then manages mods.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
import sys
from typing import Any


def _load_smod():
    """Load the shared SMOD v1/v2 parser as a standalone module.

    The a5000 loader "reuses [the a6400 Mod Loader's] on-disk SMOD v2 format", so the parser is a
    single source of truth in ``src/a6400/mod_manager/smod.py`` (pure stdlib).  We load it by file
    rather than ``from src.a6400.mod_manager.smod import ...`` so importing the a5000 engine does
    not pull in the a6400 package's ``__init__`` (which needs pyelftools and the whole BIONZ X
    engine) -- the two cameras share only this format, not a runtime.
    """
    path = Path(__file__).resolve().parents[2] / "a6400" / "mod_manager" / "smod.py"
    spec = importlib.util.spec_from_file_location("a5000_smod", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # so the module's own dataclasses can resolve annotations
    spec.loader.exec_module(mod)
    return mod


smod = _load_smod()
SmodError = smod.SmodError
parse_smod = smod.parse_smod

from .extcmd import (
    ChannelNotAttached,
    ExecDisabled,
    ExtCmdChannel,
    ExtCmdError,
    open_channel,
)

# -- camera-side paths, matched to mods/a5000/mods_loader/loader.c ----------------------------
MODS_DIR = "/android/mnt/sdcard/MODS"       # SD FUSE mount; never NAND
LOG_PATH = MODS_DIR + "/LOADER.LOG"
APPLY_FLAG = MODS_DIR + "/APPLY"
MENU_FLAG = MODS_DIR + "/MENU"
ONESHOT_FLAG = MODS_DIR + "/ONESHOT"
CARD_LOADER = MODS_DIR + "/LOADER.SO"       # dlopen works from the noexec FUSE card
TMPFS_DIR = "/android/a5k"                  # transient exec-copy area (FUSE is noexec)
INJ_PATH = TMPFS_DIR + "/A5KINJ"            # the injector must run from tmpfs
USBX_EXEC_FLAG = TMPFS_DIR + "/usbx.exec"

# FW 1.10 (CXD90014) symbol st_values, passed raw to a5kinject2 (Thumb bit kept where set):
#   __libc_dlopen_mode=c37cd  mmap=98fc0  pthread_create=52f1
FW110_OFFSETS = ("c37cd", "98fc0", "52f1")
IM_COMM = "im.elf"


@dataclass
class Payloads:
    """The built artifacts the engine pushes to the camera.

    ``injector`` is the static ARM ``a5kinject2`` binary; ``loader`` is ``mods_loader.so``.  They
    are build outputs (see ``mods/a5000/mods_loader/build.sh``), not committed, so the engine takes
    them as bytes -- resolved from a bundle at runtime, or supplied directly by tests.
    """

    injector: bytes | None = None
    loader: bytes | None = None
    offsets: tuple[str, str, str] = FW110_OFFSETS

    @property
    def ready(self) -> bool:
        return bool(self.injector and self.loader)

    @classmethod
    def from_dir(cls, build_dir: Path | str, *, offsets: tuple[str, str, str] = FW110_OFFSETS
                 ) -> "Payloads":
        """Load ``a5kinject2`` and ``mods_loader.so`` from a ``mods_loader`` build output dir."""
        d = Path(build_dir)
        inj, ldr = d / "a5kinject2", d / "mods_loader.so"
        return cls(
            injector=inj.read_bytes() if inj.is_file() else None,
            loader=ldr.read_bytes() if ldr.is_file() else None,
            offsets=offsets,
        )


@dataclass
class Status:
    connected: bool = False
    model: str = ""
    im_pid: int = 0
    plugin_attached: bool = False
    exec_available: bool = False
    sd_mounted: bool = False
    loader_injected: bool = False
    menu: bool = False
    apply: bool = False
    mods: list[dict[str, Any]] = field(default_factory=list)
    log_tail: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class CameraService:
    """Engine the GUI drives.  Open a channel with :meth:`connect`, then call the rest."""

    def __init__(self, payloads: Payloads | None = None, *, socket_addr: str | None = None,
                 data_dir: Path | None = None):
        self.payloads = payloads or Payloads()
        self.socket_addr = socket_addr
        self.data_dir = Path(data_dir) if data_dir else None
        self.ch: ExtCmdChannel | None = None

    # -- connection ---------------------------------------------------------
    def connect(self, channel: ExtCmdChannel | None = None) -> None:
        """Attach to the live channel (``channel`` injected for tests, else a real/emu cable)."""
        self.ch = channel if channel is not None else open_channel(self.socket_addr)
        # Probe once so a transport fault surfaces here.  A not-attached plug-in is still a valid
        # connected state (USB session up, a5kusbx just not injected) -- status() reports it.
        try:
            self.ch.ping()
        except ChannelNotAttached:
            pass

    def disconnect(self) -> None:
        if self.ch is not None:
            try:
                self.ch.cable.close()
            except Exception:  # pragma: no cover - best-effort teardown
                pass
            self.ch = None

    def __enter__(self) -> "CameraService":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.disconnect()

    @property
    def _c(self) -> ExtCmdChannel:
        if self.ch is None:
            raise ExtCmdError("not connected: call connect() first")
        return self.ch

    # -- low-level camera facts --------------------------------------------
    def im_pid(self) -> int:
        try:
            out = self._c.exec("%spidof %s" % (self._c.bb, IM_COMM)).split()
        except ExecDisabled:
            return 0
        return int(out[0]) if out else 0

    def loader_injected(self, pid: int | None = None, soname: str = "LOADER.SO") -> bool:
        pid = pid or self.im_pid()
        if not pid:
            return False
        out = self._c.exec("%sgrep -c %s /proc/%d/maps 2>/dev/null || echo 0" % (self._c.bb, soname, pid))
        try:
            return int(out.strip().splitlines()[-1]) > 0
        except (ValueError, IndexError):
            return False

    # -- status -------------------------------------------------------------
    def status(self) -> Status:
        s = Status()
        if self.ch is None:
            return s
        try:
            ping = self._c.ping()
            s.connected = True
            s.plugin_attached = True
            s.model = "ILCE-5000"
            for tok in ping.split():
                if tok.startswith("pid="):
                    s.im_pid = int(tok[4:]) if tok[4:].isdigit() else 0
        except ChannelNotAttached:
            s.note = "a5kusbx plug-in not attached: run the ModInject bring-up on the camera"
            return s
        s.exec_available = self._c.exec_available
        if not s.exec_available:
            s.note = ("ext-cmd channel up but EXEC disabled: create %s on the camera "
                      "(ModInject sets it) to manage mods" % USBX_EXEC_FLAG)
            return s
        s.sd_mounted = self._c.exists(MODS_DIR)
        if not s.im_pid:
            s.im_pid = self.im_pid()
        s.loader_injected = self.loader_injected(s.im_pid)
        s.menu = self._c.exists(MENU_FLAG)
        s.apply = self._c.exists(APPLY_FLAG)
        if s.sd_mounted:
            s.mods = self.list_mods()
        s.log_tail = self.read_log(tail=40)
        return s

    # -- bootstrap / loader -------------------------------------------------
    def _require_exec(self) -> ExtCmdChannel:
        ch = self._c
        if not ch.exec_available:
            raise ExecDisabled(
                "EXEC is disabled: create %s on the camera (the ModInject bring-up does this)"
                % USBX_EXEC_FLAG
            )
        return ch

    def push_loader(self) -> dict[str, Any]:
        """Push the injector to tmpfs (+x) and the loader .so to the SD card."""
        ch = self._require_exec()
        if not self.payloads.ready:
            raise ExtCmdError("payloads not available: build mods_loader.so and a5kinject2 first")
        ch.mkdir(TMPFS_DIR)
        ch.mkdir(MODS_DIR)
        ch.write_bytes(INJ_PATH, self.payloads.injector)
        ch.exec("%schmod 755 %s" % (ch.bb, INJ_PATH))
        ch.write_bytes(CARD_LOADER, self.payloads.loader)
        return {"injector": INJ_PATH, "loader": CARD_LOADER,
                "injector_md5": ch.md5(INJ_PATH), "loader_md5": ch.md5(CARD_LOADER)}

    def inject_loader(self, *, force: bool = False, soname: str = "LOADER.SO") -> dict[str, Any]:
        """Live-inject the loader into ``im.elf``.  Idempotent unless ``force``.

        ``force`` injects a fresh card copy under a new 8.3 soname so the loader's constructor
        re-runs (re-reads the markers) even though a copy is already mapped.
        """
        ch = self._require_exec()
        pid = self.im_pid()
        if not pid:
            raise ExtCmdError("im.elf not found (pidof returned nothing)")
        card = CARD_LOADER
        if force:
            soname = _next_soname(ch, pid)
            card = MODS_DIR + "/" + soname
            ch.exec("%scp %s %s" % (ch.bb, CARD_LOADER, card))
        elif self.loader_injected(pid, soname):
            return {"pid": pid, "soname": soname, "injected": False, "already": True}
        d, m, p = self.payloads.offsets
        out = ch.exec("%s %d %s %s %s %s; echo rc=$?" % (INJ_PATH, pid, card, d, m, p))
        ok = self.loader_injected(pid, soname)
        return {"pid": pid, "soname": soname, "injected": ok, "already": False, "output": out.strip()}

    def ensure_loader(self) -> dict[str, Any]:
        """Push (if payloads given) and inject the loader if it is not already mapped."""
        pid = self.im_pid()
        if pid and self.loader_injected(pid):
            return {"pid": pid, "injected": False, "already": True}
        if self.payloads.ready:
            self.push_loader()
        return self.inject_loader()

    # -- mods ---------------------------------------------------------------
    def list_mods(self) -> list[dict[str, Any]]:
        ch = self._require_exec()
        listing = ch.exec("%sls -1 %s 2>/dev/null" % (ch.bb, MODS_DIR)).split()
        mods: list[dict[str, Any]] = []
        for name in sorted(listing):
            if not name.lower().endswith(".mod"):
                continue
            entry: dict[str, Any] = {"filename": name, "path": MODS_DIR + "/" + name}
            try:
                data = ch.read_file(entry["path"])
                entry["size"] = len(data)
                # The card exposes DOS 8.3 UPPERCASE names; the shared parser's filename rule wants
                # lowercase ".mod", so validate the bytes only (the name is checked on import).
                info = parse_smod(data, filename=None)
                entry["name"] = info.name
                entry["version"] = info.version
                entry["auto_on"] = info.auto_on
                entry["valid"] = True
            except (ExtCmdError, SmodError) as e:
                entry["valid"] = False
                entry["error"] = str(e)
            mods.append(entry)
        return mods

    def import_mod_bytes(self, filename: str, data: bytes) -> dict[str, Any]:
        """Validate a ``.mod`` (bytes + 8.3 name) and push it to the card's MODS dir."""
        ch = self._require_exec()
        name = _a5000_mod_name(filename)
        parse_smod(data, filename=None)  # raises SmodError if the SMOD bytes are malformed
        target = MODS_DIR + "/" + name
        ch.write_bytes(target, data)
        return {"filename": name, "path": target, "size": len(data), "md5": ch.md5(target)}

    def remove_mod(self, filename: str) -> None:
        name = _a5000_mod_name(filename)
        self._require_exec().remove(MODS_DIR + "/" + name)

    # -- markers ------------------------------------------------------------
    def set_menu(self, on: bool) -> None:
        self._set_marker(MENU_FLAG, on)

    def set_apply(self, on: bool) -> None:
        self._set_marker(APPLY_FLAG, on)

    def _set_marker(self, flag: str, on: bool) -> None:
        ch = self._require_exec()
        (ch.touch if on else ch.remove)(flag)

    def reapply(self) -> dict[str, Any]:
        """Re-run the loader (after a marker/mod change) by injecting a fresh copy."""
        return self.inject_loader(force=True)

    # -- log ----------------------------------------------------------------
    def read_log(self, *, tail: int | None = None) -> str:
        ch = self._c
        try:
            if not ch.exists(LOG_PATH):
                return ""
            data = ch.read_file(LOG_PATH).decode(errors="replace")
        except (ExtCmdError, ExecDisabled):
            return ""
        if tail is not None:
            return "\n".join(data.splitlines()[-tail:])
        return data

    def clear_log(self) -> None:
        self._require_exec().remove(LOG_PATH)


def _a5000_mod_name(filename: str) -> str:
    """Return the DOS 8.3 ``.mod`` card name for ``filename``, or raise ``SmodError``.

    The SD FUSE driver exposes only short (8.3) UPPERCASE names, and the loader matches ``.mod``
    case-insensitively, so the card name is the uppercased basename.  The stem must be <=8 chars of
    ``A-Z 0-9 _ -`` and the extension ``MOD``.
    """
    base = filename.replace("\\", "/").rsplit("/", 1)[-1].upper()
    stem, dot, ext = base.partition(".")
    if dot != "." or ext != "MOD":
        raise SmodError("a5000 mod filename must end with .mod: %r" % filename)
    if not (1 <= len(stem) <= 8) or not all(c.isalnum() or c in "_-" for c in stem):
        raise SmodError("a5000 mod filename must be DOS 8.3 (<=8 chars A-Z0-9_-): %r" % filename)
    return base


def _next_soname(ch: ExtCmdChannel, pid: int) -> str:
    """Pick an 8.3 ``LOADERn.SO`` name not already mapped into ``im.elf``."""
    maps = ""
    try:
        maps = ch.exec("%scat /proc/%d/maps 2>/dev/null" % (ch.bb, pid))
    except ExecDisabled:
        pass
    for i in range(2, 10):
        name = "LOADER%d.SO" % i
        if name not in maps:
            return name
    return "LOADER9.SO"
