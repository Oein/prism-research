"""Hermetic tests for the a5000 Mod Manager GUI HTTP bridge (no WebView, no live USB).

The authenticated localhost server is exercised with urllib against an API bound to a
FakeCable-connected engine: static UI on GET, token/dispatch on POST, and the security rejections.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from src.a5000.mod_manager import camera_service as cs
from src.a5000.mod_manager.camera_service import CameraService
from src.a5000.mod_manager.extcmd import ExtCmdChannel
from src.a5000.mod_manager.testing import FakeCable, FakeCamera
from tools.a5000_mod_manager_gui import A5000ModManagerApi, create_web_server


class GuiBridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        (self.root / cs.MODS_DIR.lstrip("/")).mkdir(parents=True)
        cam = FakeCamera(self.root, chroot=True)
        svc = CameraService()
        svc.connect(ExtCmdChannel(FakeCable(cam), retries=5, retry_delay=0))
        self.api = A5000ModManagerApi()
        self.api.attach(svc)
        self.server, self.token = create_web_server(self.api, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _post(self, method, body=None, token=None):
        req = urllib.request.Request(
            f"{self.base}/api/{method}", data=json.dumps(body or {}).encode(),
            headers={"Content-Type": "application/json",
                     "X-ModManager-Token": self.token if token is None else token},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_get_index_injects_token(self):
        with urllib.request.urlopen(f"{self.base}/", timeout=5) as r:
            html = r.read().decode()
        self.assertIn('name="mm-token"', html)
        self.assertIn(self.token, html)

    def test_status_dispatch(self):
        code, payload = self._post("status")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["model"], "ILCE-5000")

    def test_set_menu_marker(self):
        code, payload = self._post("set_menu", {"on": True})
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue((self.root / cs.MENU_FLAG.lstrip("/")).exists())

    def test_bad_token_rejected(self):
        code, payload = self._post("status", token="wrong")
        self.assertEqual(code, 403)
        self.assertFalse(payload["ok"])

    def test_unknown_method_404(self):
        code, payload = self._post("evil")
        self.assertEqual(code, 404)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main()
