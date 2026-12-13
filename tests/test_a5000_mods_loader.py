"""Hermetic tests for the a5000 mods_loader SMOD v2 header-validation contract.

No emulator, no firmware input: this mirrors the check in mods/a5000/mods_loader/loader.c
(read_header) against synthesized 68-byte SMOD v2 headers, so the loader's accept/reject rules are
pinned. The loader C source is also scanned to confirm the apply path stays gated off by default.
"""
import os
import struct
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LOADER_C = os.path.join(HERE, "..", "mods", "a5000", "mods_loader", "loader.c")

SMOD_MAGIC = 0x444F4D53
FLAG_RELOC, FLAG_AUTO_ON, FLAG_SUBMENU, FLAG_TARGETS, FLAG_EXCL = 4, 8, 32, 64, 128
MAX_HOOKS = 8


def header(magic=SMOD_MAGIC, version=2, flags=0, code_size=256, fnv=0, bss=0,
           on_off=1, off_off=0, hooks=0, name=b"T"):
    return struct.pack("<3I32s6I", magic, version, flags, name,
                       code_size, fnv, bss, on_off, off_off, hooks)


def valid(h):
    """Reimplements loader.c read_header's predicate on a 68-byte header."""
    (magic, version, _flags, _name, code_size, _fnv, _bss, on_off, off_off, hooks) = \
        struct.unpack("<3I32s6I", h)
    return bool(magic == SMOD_MAGIC and version == 2
                and code_size and code_size <= 0x40000 and hooks <= MAX_HOOKS
                and (not on_off or ((on_off & 1) and on_off < code_size))
                and (not off_off or ((off_off & 1) and off_off < code_size)))


class HeaderValidationTest(unittest.TestCase):
    def test_header_is_68_bytes(self):
        self.assertEqual(len(header()), 68)

    def test_plain_valid_header_accepted(self):
        self.assertTrue(valid(header()))
        self.assertTrue(valid(header(flags=FLAG_AUTO_ON, hooks=0)))

    def test_bad_magic_or_version_rejected(self):
        self.assertFalse(valid(header(magic=0xDEADBEEF)))
        self.assertFalse(valid(header(version=1)))

    def test_code_size_bounds(self):
        self.assertFalse(valid(header(code_size=0)))
        self.assertFalse(valid(header(code_size=0x40001)))
        self.assertTrue(valid(header(code_size=0x40000, on_off=1, off_off=0)))

    def test_hook_count_bound(self):
        self.assertTrue(valid(header(hooks=MAX_HOOKS)))
        self.assertFalse(valid(header(hooks=MAX_HOOKS + 1)))

    def test_entry_offsets_must_be_thumb_and_in_range(self):
        self.assertFalse(valid(header(on_off=2)))             # not Thumb (bit 0 clear)
        self.assertFalse(valid(header(code_size=100, on_off=101)))  # out of range
        self.assertTrue(valid(header(code_size=100, on_off=99)))
        self.assertTrue(valid(header(on_off=0)))              # 0 = no entry


class ApplyGateTest(unittest.TestCase):
    def setUp(self):
        self.src = open(LOADER_C, encoding="utf-8").read()

    def test_apply_is_off_by_default_in_source(self):
        # run_mods applies mod code only when the APPLY marker is present; otherwise discovery-only.
        self.assertIn("int apply = exists(APPLY_FLAG);", self.src)
        self.assertIn('lg("run_mods", apply ? "apply" : "discover");', self.src)
        self.assertIn("scan_dir(DIR_SD, apply)", self.src)
        # the self-gate to im.elf is present
        self.assertIn('str_eq(comm, "im.elf", 6)', self.src)

    def test_injection_runs_inline_and_coldboot_defers_to_worker(self):
        # SD already mounted => this is a live injection whose ctor runs on the dedicated injected
        # thread => do the work inline; otherwise it is a cold-boot LD_PRELOAD (pre-main, pre-mount)
        # => defer to a worker thread that polls for the SD mount before touching anything.
        self.assertIn("if (exists(MODS_DIR)) {", self.src)
        self.assertIn('lg("loader_start", "injected");', self.src)
        self.assertIn('lg("loader_start", "deferred");', self.src)
        self.assertIn("ml_clone(worker_fn", self.src)
        self.assertIn("!exists(MODS_DIR)", self.src)   # worker waits for the mount

    def test_loader_is_sd_card_only_never_nand(self):
        # Every mod file, marker and the log live on the removable SD card; the loader must not read
        # or write NAND (/setting) except to unlink the cold-boot autostart (env.txt) for safety.
        self.assertIn('#define MODS_DIR     "/android/mnt/sdcard/MODS"', self.src)
        self.assertIn('#define LOG_PATH     MODS_DIR', self.src)
        for flag in ("APPLY_FLAG", "MENU_FLAG", "ONESHOT_FLAG"):
            # markers are defined relative to the SD MODS_DIR, not an absolute NAND path
            self.assertRegex(self.src, r"#define %s\s+MODS_DIR" % flag)
        # the ONLY /setting reference in code is env.txt, and it is used solely with ml_unlink (delete)
        code = [ln for ln in self.src.splitlines()
                if "/setting" in ln and not ln.lstrip().startswith("*")]
        self.assertEqual(code, ['#define ENV_TXT      "/setting/env.txt"'])
        self.assertIn("ml_unlink(ENV_TXT)", self.src)

    def test_names_are_dos_8_3_for_the_sd_fuse(self):
        # Sony's SD FUSE exposes only 8.3 short names, so every file the loader writes/reads by name
        # must be <=8 chars + <=3-char ext, uppercase-safe.
        for name in ('"/LOADER.LOG"', '"/APPLY"', '"/MENU"', '"/ONESHOT"'):
            self.assertIn(name, self.src)

    def test_getdents_loop_has_reclen_guard(self):
        self.assertIn("if (reclen < 20u) break;", self.src)


class MenuRowsTest(unittest.TestCase):
    """The in-process Mods-menu builder ports mm_install.py's node/property encoding to C."""

    def setUp(self):
        self.src = open(LOADER_C, encoding="utf-8").read()

    def test_menu_is_a_separate_opt_in_behind_its_own_marker(self):
        self.assertIn("MENU_FLAG", self.src)
        self.assertRegex(self.src, r'#define MENU_FLAG\s+MODS_DIR "/MENU"')
        # run_mods builds menu rows when the MENU marker is present, else falls through to apply/discover
        self.assertIn("if (exists(MENU_FLAG)) {", self.src)
        self.assertIn("build_menu(nn)", self.src)

    def test_a5000_menu_constants_match_mm_install(self):
        # These ELF virtual addresses are shared with mods/a5000/mods_menu/mm_install.py (ILCE-5000
        # 1.10). If one side changes, this pins the other.
        for needle in ("VT_AP        0x414f70u", "CC_NODE_VPTR 0x17af98u",
                       "CC_PROPS_ON  0x1a5740u", "CC_PROPS_OFF 0x1afac8u",
                       "TAB_NODE     0x480fc0u", "PAGE_NODE    0x4823ecu",
                       "MM_BASE_ID   0xF0", "ROWS_PER_PAGE 6u"):
            self.assertIn(needle, self.src)

    def test_row_property_list_encoding_matches_mm_install(self):
        # mm_install row props: (0x0,0,label),(0xA,1,2),(0xB,1,0),(0xD,1,MM_BASE+i), sorted by id.
        self.assertIn("{0u, 0u, label}, {0xAu, 1u, 2u}, {0xBu, 1u, 0u}", self.src)
        self.assertIn("{0xDu, 1u, MM_BASE_ID + (uint32_t)i}", self.src)

    def test_handlers_answer_private_ids_and_forward_the_rest(self):
        # five vtable handlers; each answers for private ProcIds and forwards other ids to the saved
        # original slot value.
        for fn in ("mm_get_value", "mm_is_gray", "mm_is_value_gray", "mm_is_invalid", "mm_set_value"):
            self.assertIn(fn, self.src)
        self.assertIn("mm_row_idx(id)", self.src)
        self.assertIn("g_orig[0])(mgr, id, out)", self.src)
        # toggling On applies the mod, Off runs its off entry
        self.assertIn("if (v == 0) lg(mod_load_on(", self.src)
        self.assertIn("else { mod_off(", self.src)

    def test_hooks_are_relocated_for_aslr_by_pad_selector(self):
        # a5000 has ASLR, so a hook's pad[0] selects the library its target_addr is relative to
        # (1 = viewUnified2, 2 = CautionConfig); the loader adds the runtime base from /proc/self/maps.
        self.assertIn("uint8_t sel = hooks[i].pad[0]", self.src)
        self.assertIn("resolve_bases(&vu, &cc, &str)", self.src)
        self.assertIn("hooks[i].target_addr += (sel == 2) ? cc : vu", self.src)
        # pad[0] == 0 keeps the legacy absolute behaviour (CXD90045)
        self.assertIn("if (!sel) continue;", self.src)

    def test_feature_mod_api_is_passed_to_on_and_consulted(self):
        # A feature mod's on(reason, api) can override how a stock menu item answers while applied.
        self.assertIn("call_entry2(base + h->on_off, 2, &g_api)", self.src)    # api passed to on()
        self.assertIn("api_force_value", self.src)
        self.assertIn("api_force_ungray", self.src)
        self.assertIn("MlApi g_api = { api_force_value, api_force_ungray }", self.src)
        # the already-hooked vtable handlers consult the override table
        self.assertIn("if (ovr_value(id, &ov)) { if (out) *out = ov; return 1; }", self.src)
        self.assertIn("if (mm_row_idx(id) >= 0 || ovr_ungray(id)) return 0;", self.src)

    def test_feature_mod_overrides_cleared_on_off(self):
        # Switching a feature-mod row Off must drop the overrides it registered.
        self.assertIn("ovr_clear_row((int)(rw - g_rows))", self.src)
        self.assertIn("g_cur_row = row;", self.src)   # overrides are tagged with the owning row

    def test_feature_mod_source_targets_view_on_tv_procid(self):
        with open(os.path.join(os.path.dirname(LOADER_C), "feature_mod.c")) as f:
            fm = f.read()
        self.assertIn("#define VIEW_ON_TV_PROCID 0xAF", fm)       # ProcId from CautionConfig
        self.assertIn("force_ungray(VIEW_ON_TV_PROCID)", fm)
        self.assertIn("const MlApi *api", fm)                      # matches the loader contract

    def test_off_reverts_hook_bytes_and_unmaps(self):
        # mod_off runs off(2), restores each hook's original bytes, and unmaps the code, so a later
        # On re-applies cleanly.
        self.assertIn("revert_hook", self.src)
        self.assertIn("ml_memcpy((void *)hk->target_addr, hk->orig_bytes, hk->patch_size)", self.src)
        self.assertIn("for (uint32_t i = 0; i < rw->h.hook_count; i++) revert_hook(", self.src)
        self.assertIn("ml_munmap(rw->base, rw->h.code_size + rw->h.bss_size)", self.src)
        self.assertIn("rw->applied = 0;", self.src)

    def test_vtable_slots_point_at_loader_handlers(self):
        # the five slot offsets and the handler-pointer write (no code cave; handlers live in this .so)
        self.assertIn("SLOT_OFF[5] = { 0x0cu, 0x20u, 0x24u, 0x30u, 0x38u }", self.src)
        self.assertIn("*(volatile uint32_t *)(vu + VT_AP + SLOT_OFF[k]) = hp[k]", self.src)

    def test_labels_strip_mod_extension(self):
        # row labels use the mod file name without the .mod suffix
        self.assertIn("drop .mod", self.src)


if __name__ == "__main__":
    unittest.main()
