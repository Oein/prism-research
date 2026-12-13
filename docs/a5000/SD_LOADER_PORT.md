# ILCE-5000 (CXD90014): SD-card mod loading, auto-boot and Mod Manager — survey and port plan

Status: **built + device-verified** (2026-12-13). Working a5000 code exists for the SD mod
**loader** ([`mods/a5000/mods_loader`](../../mods/a5000/mods_loader/README.md) — discovers, applies and
shows mods as toggle rows on the stock Application tab), delivered by **live injection** into the
running `im.elf` (`a5kinject2`), with an on-camera **ModInject** app
([`mods/a5000/modinject_app`](../../mods/a5000/modinject_app/README.md)) that performs the injection
from the camera itself with no computer. This supersedes the cold-boot LD_PRELOAD auto-boot
([`mods/a5000/sd_boot`](../../mods/a5000/sd_boot/README.md)) as the real-device path: the field a5000
always warm-resumes from a factory snapshot, so `/sbin/init` never re-runs and the LD_PRELOAD autostart
is a **no-op on a field unit** (it still works on a cold-booting emulator). This note records what Mod
Loader v2, SD auto-boot and the Mod Manager do for the `CXD90045` bodies, the facts gathered for the
a5000, what each a5000 part now does, and what remains (Mod Manager). A first real feature mod —
enabling the Wireless tab's grayed "View on TV" item — is implemented and emulator-verified.

The loader is **SD-card only**: every file it reads or writes (mods, markers, log) is on the removable
SD card (`/android/mnt/sdcard/MODS`, DOS 8.3 names); it never writes NAND. Pulling the card and a full
power cycle (warm-resume) leave the camera pristine.

**Device-verified (2026-12-13), ILCE-5000 FW 1.10:** `a5kinject2` injected `mods_loader.so` into the
live `im.elf` with no UI freeze (main thread healthy, state `S`, throughout and across repeat
injections); the `APPLY` path ran a hook-free test mod's `on(2)` inside `im.elf`; and the `MENU` path
spliced toggle rows onto the Application tab (`menu_installed`), where switching the mod's row **On**
ran its `on(2)` (`menu_on` + `testmod-on-in-im.elf`) — all off the SD card, nothing written to NAND.

Labels: **[E]** emulator, **[D]** real device (ILCE-5000 FW 1.10), **[S]** static analysis,
**[I]** inference.

## How the repository does each today (all `CXD90045`)

- **Mod Loader v2** (`tools/native_camera/mlv2/`): a shim in the zero tail of `libtestcmd.so`, a
  position-independent core from `/tmp_bt/mlv2/core.bin`, a guard that installs with `im.elf`
  threads frozen (`mlv2_guard.c`), and per-target `*_layout.py` files. Mods are `SMOD v2` files
  (`mlv2.h`) read from `mods/` on the card. The menu build appends a fake **7th "Mods" tab** and is
  written around the `CXD90045` menu (`core.c` `core_before_set_root`, which accepts only a 6- or
  7-child root; `PAS_MenuListTab`, the 7th-tab rectangle tables). There is no `CXD90014` layout.
- **SD auto-boot** (`sd_boot*.sh`, `sd_boot_hook.c`, `card_read.c`): a hook added to
  `/etc/ld.so.preload` over a `CXD90045` service mode (Jiritsu USB) spawns a worker that reads
  `MLV2.TAR` from the card by parsing FAT/exFAT off the raw block device (major 250). Evidence
  (E0681) is QEMU plus offline only.
- **Mod Manager** (`tools/mod_manager_gui.py`, `src/a6400/mod_manager/`): the supported bodies are
  hard-coded in `SUPPORTED_CATALOG_TARGETS`, `TARGET_MLV2_LAYOUTS`, `SUPPORTED_MLV2_TARGETS`,
  `USB_DEBUGGER_TARGETS` and the UI option list. Every transport is a `CXD90045` one (native USB
  debugger, Senser, Jiritsu); there is no telnet/adb transport.

The a6000 (`CXD90014`) uses none of the three; it has only the RAM-only `mm_install.py` menu rows.
The a5000 is in the same position.

## Emulator facts for the a5000 card path

Gathered in the `sony-a5000` QEMU machine with an SD image attached (`A5K_SD`, FAT), firmware 1.10:

- [E][D] The card is a **FUSE mount at `/android/mnt/sdcard`** (`FuFsys … fuse.FuFsys rw` in
  `/proc/mounts`), owned by `im.elf`, not a Linux VFS `vfat` mount. It is **read-write**: creating
  `MODS/` and writing then reading a file back works. Two properties drive the delivery design:
  the mount is **`noexec`** ([D] `execve` of a binary on the card = `EACCES`), so the injector binary
  must be copied to tmpfs (`/android/a5k`) to run — a `.so` still `dlopen`s fine straight from the
  card; and it exposes only **DOS 8.3 short names** ([E] the emulator FuFsys shows no long names; [D]
  confirmed by naming every card file 8.3-clean). This matches the a5000 RE note
  `storage/0001` (libInfraFuFsys bridges the engine Fsys to `/android/mnt/sdcard`).
- [E] The raw card block devices exist too: `/dev/mmca` (250:10) and `/dev/mmca1` (250:11), as in
  the a5000 RE note `boot/0017`.
- [E] `im.elf` links **glibc 2.11.2** with `libdl` and `libpthread` already mapped — so a preload
  `.so` can use `dlopen`/`pthread` rather than being limited to raw syscalls.
- [E] `string_korean.uxc` is a read-only private mapping inside `im.elf` (the menu rows relabel
  unreferenced strings there).
- [E] `/setting/mode` exists and is empty (no `dmode`, no `env.txt`); `/setting` is writable.
- [S] There is no `/tmp_bt` on the a5000; the writable tmpfs seen is `/android` (and `/tmp`).

## What a `CXD90014` (a5000) port of each would need

### 1. Load mods from the card in the MENU (loader)

A loader running inside `im.elf` that scans a card folder for `SMOD v2` mods, builds the menu rows
from that list with the method already proven in `mods/a5000/mods_menu` (rows and extra pages on the
Application tab, not a 7th tab), and applies a mod's hooks when its row is switched ON.

By design the Application tab *is* the mods area — this is why the row/page method from
`mods/a5000/mods_menu` was reused rather than a 7th "Mods" *tile* (as the `CXD90045` Mod Loader adds).
A separate tile would also be a viewUnified2 UI-widget change, not a node-tree edit. **[S]** `cmnViewSettingNodesNumOfRootDefault`
(CautionConfig `0x1913a4`) is 199 — the count of flat root *setting nodes*, not the six top tiles —
and `cmnViewSettingNodesRootDefault` (`0x191088`, 796 bytes) is relocated pointers (zero in the file),
so the tile grid is drawn by the UI layer (the `CXD90045` port needs `PAS_MenuListTab` and 7th-tab
rectangle tables), and a new tile needs an icon bitmap asset plus grid-geometry RE. Splicing rows onto
the stock Application tab reaches the same rows with none of that, which is why it is the chosen form.

- Reuse: the `SMOD v2` format (`mlv2.h`) and the row/option/page encoding in `mm_install.py`.
- New for the a5000: read the folder through the FUSE mount at `/android/mnt/sdcard` (the engine
  Fsys owns the card; a worker thread inside `im.elf` is the natural place), rather than the
  `CXD90045` `/tmp_bt` + raw-FAT path. The `core.c` 7th-tab build does not apply.

**Implemented, device-verified**: [`mods/a5000/mods_loader`](../../mods/a5000/mods_loader/README.md)
builds a `.so` that, loaded into `im.elf` (by live injection on real hardware, or by the autostart on a
cold-booting emulator), scans `/android/mnt/sdcard/MODS` on the SD card and **discovers and validates
SMOD v2 mods** (header check, logged to `MODS/LOADER.LOG` on the card). Verified with a hook-free test
mod on the card: `discovered …/TEST.MOD` / `code_size 232` with `im.elf` and the MENU UI healthy
([E] receipt [`docs/evidence/external-a5000-mods/README.md`](../evidence/external-a5000-mods/README.md)
§6; [D] on the ILCE-5000).

**Menu rows for the discovered mods work** (opt-in via the `MENU` marker on the card): the loader
builds a toggle row for each discovered mod on the **Application tab of Sony's own MENU**,
labelled with the mod's name, and applies the mod when the row is switched **On**. This is an
in-process port of [`mods/a5000/mods_menu`](../../mods/a5000/mods_menu/README.md) (`mm_install.py`):
the row value handlers live in the loader `.so`, so the five `CmnViewProcessDataMgr` vtable slots
point straight at them (no code cave), and the row/option/page `CmnViewSettingNode`s are built in one
anonymous mapping and spliced onto the live Application tab; library offsets are resolved from
`/proc/self/maps`. Verified [E] in the emulator — two mods (`Blackout`, `FreeCapture`) appeared as
named rows under "Application List"/"Introduction" with the stock On/Off options; switching one On
logged `menu_on …/FreeCapture.mod` and `testmod-on-in-im.elf` (the mod's `on(2)` ran inside `im.elf`),
the row's value flipped On, and the whole MENU/UI stayed healthy (receipt
[`docs/evidence/external-a5000-mods/README.md`](../evidence/external-a5000-mods/README.md) §7). **[D]
Verified on the ILCE-5000:** the `MENU` payload spliced the rows (`menu_installed`), the user saw the
mod row on the Application tab and switched it **On**, which logged `testmod-on-in-im.elf` + `menu_on`
with `im.elf` healthy (state `S`).

**Auto-apply also works** (opt-in via the `APPLY` marker, no menu rows): the loader maps each auto-on
mod RWX, verifies its FNV-1a and runs its `on(2)`. Verified [E] in the emulator (receipt §6) and [D] on
the ILCE-5000 (`run_mods apply` → `testmod-on-in-im.elf` → `applied`). Two fixes were needed for the
cold-boot worker path: a per-CPU `ml_cacheflush` instead of `ml_flush_all`'s affinity juggling (hangs
off the main thread), and PIC mod code (`-fpie`, so the mod runs at the loader's mmap base). On the
injection path the constructor runs on the dedicated injected thread and applies inline; on the
cold-boot LD_PRELOAD path it defers to the mount-polling worker (the constructor is pre-main there).

Switching a row **Off** runs the mod's `off(2)`, restores every hook's original bytes and unmaps the
code; switching On again re-applies. The full On/Off/On cycle was verified in the emulator with a
hook-free mod (receipt §7).

**Hooks are ASLR-aware now.** The a5000 loads libraries at a different base every boot
(`viewUnified2.so` observed at `0x1410e000`, `0x137c2000`, `0x1426b000`), so a fixed absolute
`target_addr` — the model inherited from the fixed-address `CXD90045` bodies — cannot work. The loader
reads `SmodV2Hook.pad[0]` as a library selector (0 = absolute, 1 = viewUnified2, 2 = CautionConfig;
documented in `mlv2.h`, `pad[0] = 0` keeps CXD90045 behaviour byte-for-byte) and, when non-zero,
resolves the library's runtime base from `/proc/self/maps` (`resolve_bases`) and patches
`base + target_addr`. Verified in the emulator with a **no-op hook** (`tmpl == orig_bytes`, 4 bytes)
into a live `viewUnified2` function (`PAS_BtnImageTp::cast`, `vu+0x2c7d44`): toggling the row On
logged `menu_on` + `testmod-on-in-im.elf` — i.e. the relocated address matched the original bytes and
the hook applied (a wrong relocation would have failed the `orig_bytes` compare and logged
`menu_on_fail`); Off reverted it; `im.elf` stayed healthy (receipt §8).

Still open — **real feature mods**: the relocation + apply/revert engine is proven, but each feature
still needs its own reverse-engineered hook site and a non-identical patch (the verified hook is a
no-op). The libraries are richly symboled (`viewUnified2.so` exports 1406 functions, 2766 dynsyms;
`CautionConfig.so` 10344), so finding sites is tractable; choosing a feature, writing its patch and
verifying the effect in the emulator is per-feature work. The `RLC1`/`SMNU`/`TGT1`/`EXC1` trailers are
also not yet handled by the a5000 loader.

An attempt to auto-pick a clean *byte-patch* feature site found the a5000 menu logic is not built from
small per-item gates. **[S]** Scanning the `viewUnified2`/`CautionConfig` exported symbols for a trivial
constant-return accessor (`movs r0,#imm; bx lr`) that could be inline-patched returned none. **[S]**
Decompiling the menu value/gray accessor with Ghidra (`FUN_00193670`, 6642 bytes, the function the
`CmnViewProcessDataMgr` vtable slots at `0x19442b`/`0x1943d3`/`0x1944ef` point into) shows it is one
large `switch(prop_id)` that reads each setting with `BackupManager::Bkup_Read(key, &out)` — i.e. menu
state lives in backup storage behind a shared dispatcher, not in standalone per-feature gates.

Rather than byte-patch that dispatcher, feature mods reuse the vtable interception the menu loader
already installs. A feature mod's `on(reason, api)` receives a small API; `api->force_value(id, v)` and
`api->force_ungray(id)` register overrides that the loader's own `getValue`/`isGray`/`isInvalid`
handlers apply to a *stock* ProcId, and that are dropped when the row is switched Off. No mid-function
detour, so no wedge risk.

**[E] First feature mod, verified.** `mods/a5000/mods_loader/feature_mod.c` enables the Wireless tab's
"View on TV" item, which the firmware grays out with no connection present (ProcId `0xAF`, taken from
`cmnViewSettingPropertyListViewOnTvRoot` in `CautionConfig` — the id-`0xD` triple; its id-`0x0` label
resid is the string "TV에서 보기"). With the mod Off the item is gray ("this function is currently
unavailable" on select); switching its row On logged `feature-on-viewontv-ungray` + `menu_on` and the
Wireless tab then showed "View on TV" selectable (white) while the two sibling items the mod does not
target ("Send to Smartphone", "Send to Computer") stayed gray; Off logged `feature-off` + `menu_off`
and dropped the override. `im.elf` healthy throughout (receipt §9).

Further feature mods that need a *non-identical byte patch* (not just a stock-item override) would
detour such a dispatcher, intercepting one `case`/`prop_id` and tail-calling the original (the SMOD v2
jump-template + `orig_bytes` trampoline supports this), with the effect confirmed in the emulator —
which, being card- and sensor-less, cannot exercise every feature. That remains per-feature RE.

### 1b. Deliver the loader into the running `im.elf` (live injection — the real-device path)

On the field a5000 the loader is put into `im.elf` by **live injection**, not a preload.
[`mods/a5000/mods_loader/a5kinject2.c`](../../mods/a5000/mods_loader/a5kinject2.c) ptrace-attaches to
the running `im.elf` and loads `mods_loader.so` into it. The injector's one subtlety is thread safety:
`dlopen` calls `malloc`, so hijacking `im.elf`'s **main** thread to call `__libc_dlopen_mode` can
self-deadlock on the main thread's own malloc-arena lock and freeze the UI (the v1 failure — a race
that froze 2 of 3 attempts on the device). `a5kinject2` instead borrows the main thread only to `mmap`
a region, poke a trampoline and `pthread_create` a fresh thread, then restores and detaches; `dlopen`
runs on that **new** thread, which can hold no lock. [D] Verified on the ILCE-5000: injected with no UI
freeze, main thread state `S` throughout and across repeat injections.

Because `a5kinject2` runs on a host and the SD FUSE mount is `noexec`, on the device the injector binary
is copied from the card to tmpfs and run there (`A5KINJ` → `/android/a5k/inj`), pointed at the loader
`.so` still on the card. This is driven two ways, both **SD-card only** (nothing on NAND):

- **On-camera, no computer:** the **ModInject** app
  ([`mods/a5000/modinject_app`](../../mods/a5000/modinject_app/README.md), package `dev.oein.minj`) runs
  the injector as root from the camera itself, through the camera's own `bootin.elf` OSAL root path. It
  is the a5000's answer to "no autostart on a warm-resuming body": the user launches it once per full
  power-off. [E] The inject wrapper was verified as root in the emulator (loader injected, `maps=7`,
  `im.elf` `S`; idempotent re-inject skipped); the APK builds and is PMCA-installable.
- **From a PC (out-of-band):** a host tool over the user's own telnet/USB stages the card and runs the
  injector. This transport is the user's, not the repository's (see §3: there is no in-repo telnet/adb
  transport). [D] This was the first real-device bring-up of the loader.

### 2. Start at power-on (sdboot) — emulator cold boot only

The a5000 RE (`boot/0003` of Oein/a5000-cfw) shows `/sbin/init` reads `/setting/env.txt` and honours
`LD_PRELOAD` only when `/setting/mode/dmode` exists, and the preload is inherited into `im.elf` — the
a5000 equivalent of the `CXD90045` `/etc/ld.so.preload` route.

**Important: this is a no-op on a field camera.** The field a5000 always warm-resumes from the factory
WBI snapshot (`boot/0005`), so `/sbin/init` never re-runs and no `LD_PRELOAD` autostart fires. It works
only on a **cold-booting emulator**, which is where the loader's deferred-worker path is exercised.
Field delivery is live injection (§1b). It also writes `/setting` (NAND), which the loader itself now
avoids entirely — so this autostart is kept as an emulator test fixture, not a field mechanism.

**It is implemented for that purpose**: [`mods/a5000/sd_boot/install_autostart.py`](../../mods/a5000/sd_boot/README.md)
installs and removes exactly that autostart plumbing (it writes only `/setting/env.txt`,
`/setting/mode/dmode` and copies a caller-supplied `.so` under `/setting`; it carries no payload of its
own and writes no firmware byte). Its config builders are covered hermetically by
`tests/test_a5000_sd_boot.py`, and the tool was **verified end to end in the emulator** with a benign
marker `.so`: after `install` and a cold reboot of the same NAND, the marker's constructor had run
inside `im.elf` and `marker.so` was mapped in `/proc/<im.elf>/maps`; `--remove` cleared both files
(receipt [`docs/evidence/external-a5000-mods/README.md`](../evidence/external-a5000-mods/README.md) §5).

### 3. Mod Manager

The a5000 must **not** be added to the `CXD90045` target lists, for two grounded reasons:

- **It would be a forbidden compatibility claim.** `docs/ADDING_A_BIONZX_CAMERA.md` forbids a profile
  that "claims execution or compatibility for a body that has never been run". Every body in
  `SUPPORTED_MLV2_TARGETS` (`src/a6400/mod_manager/tools_bundle.py`, `catalog.py`) has a real,
  reverse-engineered `TARGET_MLV2_LAYOUTS` entry with its own hook addresses (`ilce_6400a`:
  `set_root 0x134F58A4`; `ilce_6100`: `0x15B92C0C`; etc., in `camera_service.py`). A body not in
  `TARGET_MLV2_LAYOUTS` **silently falls back to `ilce_6400`'s `CXD90045` addresses**
  (`camera_service.py` `resolve_bases`, `.get(target_id, TARGET_MLV2_LAYOUTS["ilce_6400"])`), which are
  wrong for the a5000 (`CXD90014`, different libraries) — so registering without a real a5000 layout is
  both false and broken.
- **It is architecturally the wrong model.** The Mod Manager drives the Mod Loader v2 **core** (the
  `set_root` menu hook, the 7th-tab `core.c`) over `CXD90045` USB transports (native debugger, Senser,
  Jiritsu). The a5000 uses none of these: its loader is `mods_loader` delivered by live injection
  (`a5kinject2`, on-camera via the ModInject app), which splices rows onto the stock Application tab
  in-process (no 7th tab, no `set_root` hook) and reads mods from the FUSE card mount, not a USB
  transport. The a5000's "Mod Manager equivalent" already exists as that loader plus ModInject; it does
  not belong in the `CXD90045` lists.

An honest a5000 entry in the manager would need a real a5000 `TARGET_MLV2_LAYOUTS` (the hook-site RE
above), an a5000 transport, and a run on hardware — none of which exist.

This is the repository's written policy, not a judgement call. `docs/ADDING_A_BIONZX_CAMERA.md`'s
"What we will not merge" list names, verbatim, "A profile that claims execution or compatibility for a
body that has never been run", and the same document records that the a5000 is **emulator-only** and is
deliberately kept **out of `DEFAULT_REGISTRY`**, in `CXD90014_REGISTRY`. Putting the a5000 into the
Mod Manager's user-facing supported lists would present it to users as a camera they can run mods on,
which is exactly that claim — all a5000 work here is emulator-only, nothing has run on hardware.

The one Mod Manager path that is *mechanism*-compatible with the a5000 is SD-card staging
(`sd_sync.py`): it copies `*.mod` files to `<card>/mods/` (target-agnostic) and separately exports the
`CXD90045`-only `MLV2.TAR` SD-boot image. The file copy would land mods where an a5000 card loader can
read them, but staging files is not the same as a *supported target*: it still needs a verified a5000
catalog and a hardware run before the manager may advertise the a5000, so no `SUPPORTED_*` entry is
added. The a5000's actual mod manager is the on-camera Application-tab menu built here.

Rather than force the a5000 into the `CXD90045` manager, a **dedicated a5000 Mod Manager** now
exists as its own tool — host engine, CLI and GUI in `src/a5000/mod_manager` + `tools/
a5000_mod_manager_gui.py`, camera-side channel in `mods/a5000/mod_manager` — on the a5000's own
transport (the stock-MTP `a5kusbx` ext-cmd channel) and loader (live injection). This is exactly the
"an a5000 transport, and a run on hardware" an honest entry would need, kept separate from the
`CXD90045` lists so no false compatibility is advertised. It is built and hermetically tested (34
offline tests); the end-to-end flow over a live camera is not yet verified. See
[`MOD_MANAGER.md`](MOD_MANAGER.md).

## What is and is not claimed

**Done and device-verified (ILCE-5000, FW 1.10):** (1) SD mod loading — discover, `APPLY` auto-apply,
and `MENU` toggle rows on the Application tab — delivered by live injection (`a5kinject2`), all off the
SD card with nothing written to NAND; the on-camera ModInject app performs the injection with no
computer (app APK built + inject wrapper emulator-verified; final on-camera APK install+run is the
remaining device step).

**Emulator only:** (2) the cold-boot `LD_PRELOAD` auto-boot (`mods/a5000/sd_boot`) — by design, since
it is a no-op on a warm-resuming field camera and writes NAND; the field path is §1b.

**Built + hermetically tested, device flow not yet verified:** (3) a **dedicated a5000 Mod Manager**
(`src/a5000/mod_manager`, `tools/a5000_mod_manager_gui.py`, `mods/a5000/mod_manager`) over the
stock-MTP `a5kusbx` ext-cmd channel — bring-up, live-inject the loader, and manage SD mods. 34
offline tests pass; the end-to-end flow over a live camera (emulator, then device) is the next
milestone. The a5000 is still deliberately **not** registered in the `CXD90045` manager's supported
lists (the policy reasons above stand). See [`MOD_MANAGER.md`](MOD_MANAGER.md).

**Not done:** real **hooked** feature mods beyond the emulator-verified stock-item override
(`feature_mod.c`), and the `RLC1`/`SMNU`/`TGT1`/`EXC1` SMOD v2 trailers. The emulator, being card-
and sensor-less, cannot exercise every feature's visible effect; those remain per-feature RE +
device checks.
