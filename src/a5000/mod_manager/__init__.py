"""a5000 Mod Manager engine: manage SD-card mods over the stock-USB ext-cmd channel.

The a5000 warm-resumes from a factory snapshot and forbids NAND writes, so -- unlike the BIONZ X
(a6400) Mod Manager, which installs a persistent ``/etc/ld.so.preload`` loader over USB -- there is
no persistent install.  The loader (``mods/a5000/mods_loader``) is live-injected into ``im.elf``
once per power-off, and all state lives on the removable SD card.  This package drives that over
the ``a5kusbx`` ext-cmd USB channel (see :mod:`~src.a5000.mod_manager.extcmd`).
"""
from .extcmd import (
    ChannelNotAttached,
    ExecDisabled,
    ExtCmdChannel,
    ExtCmdError,
    CameraInfo,
    open_channel,
)

__all__ = [
    "CameraInfo",
    "ChannelNotAttached",
    "ExecDisabled",
    "ExtCmdChannel",
    "ExtCmdError",
    "open_channel",
]
