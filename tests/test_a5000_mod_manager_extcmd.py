"""Hermetic tests for the a5000 Mod Manager ext-cmd transport (no live USB, no emulator).

The host client (:mod:`src.a5000.mod_manager.extcmd`) is driven against :class:`FakeCable`, a
faithful PTP + A5KX responder whose filesystem is a real temp dir, so framing, the busy/retry and
``0x2006`` paths, chunked ``write_bytes``, md5 verification and the EXEC opt-in gate are all
exercised end-to-end without hardware.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from src.a5000.mod_manager.extcmd import (
    ChannelNotAttached,
    ExecDisabled,
    ExtCmdChannel,
    ExtCmdError,
)
from src.a5000.mod_manager.testing import FakeCable, FakeCamera


def channel(camera: FakeCamera) -> ExtCmdChannel:
    return ExtCmdChannel(FakeCable(camera), retries=5, retry_delay=0)


class PingInfoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cam = FakeCamera(Path(self.tmp.name), pid=148)
        self.ch = channel(self.cam)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ping_echoes_and_carries_identity(self):
        out = self.ch.ping("hello a5000")
        self.assertIn("hello a5000", out)
        self.assertIn("pid=148", out)

    def test_info_parses_counters_and_fills_pid_from_ping(self):
        info = self.ch.info()
        self.assertTrue(info.attached)
        self.assertEqual(info.pid, 148)  # INFO carries no pid; filled via a PING probe
        self.assertGreaterEqual(info.attach_count, 1)

    def test_seq_increments_each_request(self):
        self.ch.ping()
        self.ch.ping()
        self.assertGreaterEqual(self.ch._seq, 2)


class NotAttachedTest(unittest.TestCase):
    def test_unattached_plugin_surfaces_0x2006(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cam = FakeCamera(Path(tmp.name), attached=False)
        ch = channel(cam)
        with self.assertRaises(ChannelNotAttached):
            ch.ping()


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cam = FakeCamera(self.root)
        self.ch = channel(self.cam)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_small_file_byte_exact(self):
        p = self.root / "LOADER.LOG"
        p.write_bytes(b"loader_start injected\nrun_mods apply\n")
        self.assertEqual(self.ch.read_file(str(p)), p.read_bytes())

    def test_read_spans_multiple_chunks(self):
        # Larger than one MAX_CHUNK so read_file must loop.
        from src.a5000.mod_manager.extcmd import MAX_CHUNK

        data = os.urandom(MAX_CHUNK + 1234)
        p = self.root / "big.bin"
        p.write_bytes(data)
        self.assertEqual(self.ch.read_file(str(p)), data)

    def test_read_missing_file_raises(self):
        with self.assertRaises(ExtCmdError):
            self.ch.read_file(str(self.root / "nope"))


class ExecGateTest(unittest.TestCase):
    def test_exec_disabled_raises(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cam = FakeCamera(Path(tmp.name), exec_enabled=False)
        ch = channel(cam)
        self.assertFalse(ch.exec_available)
        with self.assertRaises(ExecDisabled):
            ch.exec("echo hi")

    def test_exec_runs_when_enabled(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ch = channel(FakeCamera(Path(tmp.name), exec_enabled=True))
        self.assertTrue(ch.exec_available)
        self.assertEqual(ch.exec("echo hi").strip(), "hi")


class WriteBytesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ch = channel(FakeCamera(self.root))

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_small_file_roundtrips_and_verifies(self):
        target = self.root / "MODS" / "TEST.MOD"
        data = bytes(range(256)) * 3  # includes NUL and high bytes
        self.ch.write_bytes(str(target), data)
        self.assertEqual(target.read_bytes(), data)

    def test_write_spans_many_chunks(self):
        target = self.root / "MODS" / "LOADER.SO"
        data = os.urandom(5000)  # well past the 1 KiB EXEC command limit
        self.ch.write_bytes(str(target), data)
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual(self.ch.md5(str(target)), hashlib.md5(data).hexdigest())

    def test_touch_and_remove_markers(self):
        apply_flag = self.root / "MODS" / "APPLY"
        self.ch.touch(str(apply_flag))
        self.assertTrue(apply_flag.exists())
        self.assertTrue(self.ch.exists(str(apply_flag)))
        self.ch.remove(str(apply_flag))
        self.assertFalse(apply_flag.exists())
        self.assertFalse(self.ch.exists(str(apply_flag)))


if __name__ == "__main__":
    unittest.main()
