"""Hermetic tests for the a5000 Mod Manager engine (no live USB, no emulator).

:class:`CameraService` is driven against :class:`FakeCable`/:class:`FakeCamera` with ``chroot`` on,
so the ext-cmd file helpers run against a temp dir while ``pidof im.elf``, ``/proc/<pid>/maps`` and
the ``a5kinject2`` run are simulated.  This pins the status, bring-up (push + live inject) and
SD-mod management contract.
"""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from src.a5000.mod_manager import camera_service as cs
from src.a5000.mod_manager.camera_service import CameraService, Payloads, SmodError
from src.a5000.mod_manager.extcmd import ExtCmdChannel, ExtCmdError
from src.a5000.mod_manager.testing import FakeCable, FakeCamera


def make_mod(name: str = "Test Mod", code: bytes = b"\x70\x47\x00\xbf") -> bytes:
    hdr = struct.pack("<III32s6I", cs.smod.SMOD_MAGIC, 2, 0, name.encode()[:31],
                      len(code), cs.smod.fnv1a_32(code), 0, 0, 0, 0)
    return hdr + code


def service(root: Path, *, exec_enabled: bool = True, attached: bool = True,
            payloads: Payloads | None = None):
    cam = FakeCamera(root, exec_enabled=exec_enabled, attached=attached, chroot=True)
    svc = CameraService(payloads=payloads)
    svc.connect(ExtCmdChannel(FakeCable(cam), retries=5, retry_delay=0))
    return svc, cam


def card_dir(root: Path) -> Path:
    d = root / cs.MODS_DIR.lstrip("/")
    d.mkdir(parents=True, exist_ok=True)
    return d


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_not_attached_reports_bringup_note(self):
        svc, _ = service(self.root, attached=False)
        st = svc.status()
        self.assertFalse(st.connected)
        self.assertIn("ModInject", st.note)

    def test_exec_disabled_reports_usbx_exec_note(self):
        svc, _ = service(self.root, exec_enabled=False)
        st = svc.status()
        self.assertTrue(st.connected)
        self.assertFalse(st.exec_available)
        self.assertIn("usbx.exec", st.note)

    def test_full_status_reports_card_state(self):
        d = card_dir(self.root)
        (d / "TEST.MOD").write_bytes(make_mod("Hello"))
        (d / "MENU").write_bytes(b"")
        (d / "LOADER.LOG").write_bytes(b"loader_start injected\nrun_mods discover\n")
        svc, _ = service(self.root)
        st = svc.status()
        self.assertTrue(st.connected and st.exec_available and st.sd_mounted)
        self.assertEqual(st.im_pid, 148)
        self.assertTrue(st.menu)
        self.assertFalse(st.apply)
        self.assertFalse(st.loader_injected)
        names = {m["filename"]: m for m in st.mods}
        self.assertIn("TEST.MOD", names)
        self.assertTrue(names["TEST.MOD"]["valid"])
        self.assertEqual(names["TEST.MOD"]["name"], "Hello")
        self.assertIn("loader_start injected", st.log_tail)


class LoaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.payloads = Payloads(injector=b"\x7fELF" + b"INJECTOR" * 20,
                                 loader=b"\x7fELF" + b"LOADERSO" * 30)

    def test_push_writes_injector_and_loader(self):
        svc, _ = service(self.root, payloads=self.payloads)
        out = svc.push_loader()
        inj = self.root / cs.INJ_PATH.lstrip("/")
        card = self.root / cs.CARD_LOADER.lstrip("/")
        self.assertEqual(inj.read_bytes(), self.payloads.injector)
        self.assertEqual(card.read_bytes(), self.payloads.loader)
        self.assertEqual(out["loader"], cs.CARD_LOADER)

    def test_inject_is_idempotent(self):
        svc, cam = service(self.root, payloads=self.payloads)
        svc.push_loader()
        first = svc.inject_loader()
        self.assertTrue(first["injected"])
        self.assertIn("LOADER.SO", cam.mapped)
        second = svc.inject_loader()
        self.assertFalse(second["injected"])
        self.assertTrue(second["already"])

    def test_reapply_injects_fresh_soname(self):
        svc, cam = service(self.root, payloads=self.payloads)
        svc.push_loader()
        svc.inject_loader()
        again = svc.reapply()
        self.assertTrue(again["injected"])
        self.assertEqual(again["soname"], "LOADER2.SO")
        self.assertIn("LOADER2.SO", cam.mapped)

    def test_ensure_loader_pushes_then_injects(self):
        svc, cam = service(self.root, payloads=self.payloads)
        res = svc.ensure_loader()
        self.assertTrue(res["injected"])
        self.assertIn("LOADER.SO", cam.mapped)

    def test_push_without_payloads_raises(self):
        svc, _ = service(self.root)  # no payloads
        with self.assertRaises(ExtCmdError):
            svc.push_loader()

    def test_payloads_from_dir(self):
        bd = self.root / "build"
        bd.mkdir()
        (bd / "a5kinject2").write_bytes(b"INJ")
        (bd / "mods_loader.so").write_bytes(b"LDR")
        p = Payloads.from_dir(bd)
        self.assertEqual((p.injector, p.loader), (b"INJ", b"LDR"))
        self.assertTrue(p.ready)
        self.assertFalse(Payloads.from_dir(self.root / "empty").ready)


class ModManagementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        card_dir(self.root)
        self.svc, _ = service(self.root)

    def test_import_valid_mod_writes_to_card(self):
        res = self.svc.import_mod_bytes("A5KTEST.MOD", make_mod("Imported"))
        card = self.root / cs.MODS_DIR.lstrip("/") / "A5KTEST.MOD"
        self.assertEqual(card.read_bytes(), make_mod("Imported"))
        self.assertEqual(res["filename"], "A5KTEST.MOD")

    def test_import_malformed_mod_raises(self):
        with self.assertRaises(SmodError):
            self.svc.import_mod_bytes("BAD.MOD", b"NOPE" + make_mod()[4:])

    def test_import_rejects_non_8_3_name(self):
        with self.assertRaises((ExtCmdError, SmodError, ValueError)):
            self.svc.import_mod_bytes("toolongname.mod", make_mod())

    def test_set_and_clear_markers(self):
        self.svc.set_menu(True)
        self.assertTrue((self.root / cs.MENU_FLAG.lstrip("/")).exists())
        self.svc.set_apply(True)
        self.assertTrue((self.root / cs.APPLY_FLAG.lstrip("/")).exists())
        self.svc.set_apply(False)
        self.assertFalse((self.root / cs.APPLY_FLAG.lstrip("/")).exists())

    def test_remove_mod(self):
        self.svc.import_mod_bytes("GONE.MOD", make_mod())
        card = self.root / cs.MODS_DIR.lstrip("/") / "GONE.MOD"
        self.assertTrue(card.exists())
        self.svc.remove_mod("GONE.MOD")
        self.assertFalse(card.exists())


if __name__ == "__main__":
    unittest.main()
