"""Hermetic tests for the a5000 Mod Manager CLI (argparse + a status/list round-trip)."""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from src.a5000.mod_manager import camera_service as cs
from src.a5000.mod_manager import cli
from src.a5000.mod_manager.extcmd import ExtCmdChannel
from src.a5000.mod_manager.testing import FakeCable, FakeCamera


class ParserTest(unittest.TestCase):
    def test_subcommands_parse(self):
        p = cli.build_parser()
        self.assertEqual(p.parse_args(["status"]).cmd, "status")
        self.assertEqual(p.parse_args(["--socket", "127.0.0.1:9", "menu", "on"]).state, "on")
        self.assertTrue(p.parse_args(["inject", "--force"]).force)
        self.assertEqual(p.parse_args(["import", "A.MOD", "f"]).name, "A.MOD")


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        (self.root / cs.MODS_DIR.lstrip("/")).mkdir(parents=True)
        self.cam = FakeCamera(self.root, chroot=True)

    def _run(self, argv) -> str:
        cam = self.cam

        def fake_connect(svc, channel=None):
            svc.ch = ExtCmdChannel(FakeCable(cam), retries=5, retry_delay=0)
            svc.ch.ping()

        buf = io.StringIO()
        with mock.patch.object(cs.CameraService, "connect", fake_connect), \
                redirect_stdout(buf):
            rc = cli.main(argv)
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def test_status_emits_json(self):
        out = self._run(["status"])
        self.assertIn('"model": "ILCE-5000"', out)
        self.assertIn('"connected": true', out)

    def test_menu_marker_roundtrips(self):
        self._run(["menu", "on"])
        self.assertTrue((self.root / cs.MENU_FLAG.lstrip("/")).exists())


if __name__ == "__main__":
    unittest.main()
