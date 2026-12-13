"""Hermetic test for the ModInject bring-up wrapper (mods/a5000/modinject_app/jni/minj_start.sh).

No camera, no root: the script's paths (B/RUN/MODS/PROC) are overridden to a temp sandbox with a
fake BusyBox (real coreutils + a canned ``pidof im.elf``), a fake injector that appends the .so to
a fake ``/proc/<pid>/maps``, and staged card payloads.  This pins the logic: inject the A5KUSBX.SO
channel plug-in + set usbx.exec, inject the LOADER.SO loader, idempotent re-run, ok/fail accounting.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

WRAPPER = Path(__file__).resolve().parents[1] / "mods/a5000/modinject_app/jni/minj_start.sh"


def _exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@unittest.skipUnless(os.name == "posix" and Path("/bin/sh").exists(), "needs a POSIX /bin/sh")
class ModInjectWrapperTest(unittest.TestCase):
    PID = "148"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run = self.root / "run"
        self.mods = self.root / "card" / "MODS"
        self.proc = self.root / "proc"
        self.run.mkdir(parents=True)
        self.mods.mkdir(parents=True)
        (self.proc / self.PID).mkdir(parents=True)
        self.maps = self.proc / self.PID / "maps"
        self.maps.write_text("")
        (self.proc / self.PID / "stat").write_text("%s (im.elf) S 1 1 1\n" % self.PID)

        # fake BusyBox: pidof is canned, every other applet is the real tool
        self.bb = self.root / "bb"
        _exe(self.bb, '#!/bin/sh\na="$1"; shift\ncase "$a" in\n  pidof) echo %s ;;\n'
                      '  *) exec "$a" "$@" ;;\nesac\n' % self.PID)
        # fake injector A5KINJ: args <pid> <so> <offs...>; "maps" it by appending to the fake maps
        _exe(self.mods / "A5KINJ",
             '#!/bin/sh\necho "b6f00000-b6f10000 r-xp 0 0:0 0 $2" >> %s\n' % self.maps)
        (self.mods / "A5KUSBX.SO").write_bytes(b"\x7fELFusbx")
        (self.mods / "LOADER.SO").write_bytes(b"\x7fELFldr")

    def _run(self, app_pid="999"):
        env = {**os.environ, "B": str(self.bb), "RUN": str(self.run),
               "MODS": str(self.mods), "PROC": str(self.proc)}
        subprocess.run(["/bin/sh", str(WRAPPER), app_pid, "nonce7"],
                       env=env, timeout=30, check=True)
        return (self.run / "minj.out").read_text()

    def test_injects_both_payloads_and_enables_exec(self):
        out = self._run()
        self.assertIn("minj nonce7", out)
        self.assertIn("injecting A5KUSBX.SO", out)
        self.assertIn("injecting LOADER.SO", out)
        self.assertIn("EXEC enabled", out)
        self.assertIn("exit=0", out)
        self.assertTrue((self.run / "usbx.exec").exists())
        maps = self.maps.read_text()
        self.assertIn("A5KUSBX.SO", maps)
        self.assertIn("LOADER.SO", maps)

    def test_idempotent_second_run_skips(self):
        self._run()
        out = self._run()
        self.assertIn("already has A5KUSBX.SO", out)
        self.assertIn("already has LOADER.SO", out)
        self.assertIn("exit=0", out)
        # the injector must not have mapped a second copy
        self.assertEqual(self.maps.read_text().count("A5KUSBX.SO"), 1)

    def test_missing_injector_reports_payload_missing(self):
        (self.mods / "A5KINJ").unlink()
        out = self._run()
        self.assertIn("result: payload missing", out)
        self.assertIn("exit=1", out)

    def test_usbx_only_payload(self):
        (self.mods / "LOADER.SO").unlink()
        out = self._run()
        self.assertIn("injecting A5KUSBX.SO", out)
        self.assertIn("exit=0", out)
        self.assertTrue((self.run / "usbx.exec").exists())
        self.assertNotIn("LOADER.SO", self.maps.read_text())


if __name__ == "__main__":
    unittest.main()
