# a5000 SD mod loader

`loader.c` builds `mods_loader.so`, loaded into `im.elf` on the a5000 (ILCE-5000 1.10, CXD90014). It is
the CXD90014 counterpart of [Mod Loader v2](../../../tools/native_camera/mlv2) and reuses its on-disk
**SMOD v2** format (`mlv2.h`) and syscall helpers (`mlv2_sys.h`).

Everything the loader reads or writes lives on the **removable SD card** (`/android/mnt/sdcard/MODS`,
`MODS_DIR`); it never touches NAND. Pulling the card and a full power cycle leave the camera pristine.

## How it reaches `im.elf`

- **Live injection — the real-device path.** The field a5000 always warm-resumes from a factory WBI
  snapshot, so `/sbin/init` (hence any `LD_PRELOAD` autostart) never re-runs: injection is the only way
  onto a field unit. `a5kinject2` (`a5kinject2.c`) ptrace-attaches to the running `im.elf` and loads
  `mods_loader.so` into it. The SD card is already mounted and `im.elf`'s `main()` has already run, and
  the injector runs the `.so` constructor on a **dedicated injected thread** (never `im.elf`'s main/UI
  thread), so the constructor does its work inline.
- **Cold-boot `LD_PRELOAD` — emulator only.** The constructor runs pre-`main`, before the SD FUSE mount,
  so it defers to a worker thread (raw `clone` sharing `im.elf`'s address space) that polls for the
  mount and then works off the main thread.

## What it does

A marker file in `MODS_DIR` selects the behaviour (default is discovery-only):

- **`MENU` (recommended) — toggle rows in Sony's own MENU.** A row is built for each discovered mod on
  the **Application tab**, labelled with the mod's name (minus `.mod`), with the stock On/Off options.
  Choosing **On** applies the mod (map RWX → FNV-1a verify → hooks → `on(2)`); **Off** runs its `off(2)`,
  reverts its hook bytes and unmaps the code (On again re-applies). This is an in-process port of
  [`mods/a5000/mods_menu`](../mods_menu/README.md): the row value handlers live in this `.so`, so the
  five `CmnViewProcessDataMgr` vtable slots point straight at them (no code cave), and the
  row/option/page `CmnViewSettingNode`s are built in one anonymous mapping and spliced onto the live
  Application tab (library bases resolved from `/proc/self/maps`).
- **`APPLY` — auto-apply.** Maps, FNV-verifies and runs `on(2)` for every auto-on mod; no menu rows.
- **(neither) — discovery only.** Validates and logs each mod's SMOD v2 header (magic, version, sizes,
  entry offsets, hook count) to `MODS_DIR/LOADER.LOG`.

## Build

```
mods/a5000/mods_loader/build.sh OUTDIR            # OUTDIR/mods_loader.so
mods/a5000/mods_loader/build.sh OUTDIR testmod    # + OUTDIR/{testmod,feature_mod}.elf
mods/a5000/mods_loader/build.sh OUTDIR inject      # + OUTDIR/a5kinject2 (host-run ptrace injector)
```

The loader and mods build with `clang` (freestanding ARM). `a5kinject2` is a **static glibc-ARM EABI**
binary that must match the camera's glibc 2.11 soft-float ABI, so it is built with the Ubuntu 12.04
`arm-linux-gnueabi` gcc 4.6 toolchain in the `a5k-cross` docker image (override with `A5K_INJECT_CC` to
build without docker). The test mod is packed into SMOD v2 with the shared tool:

```
python -m tools.research.pack_mod_v2 --elf OUTDIR/testmod.elf --name "A5K Test" \
    --on tm_on --off tm_off --bss 4 --auto-on --out A5KTest.mod
```

## Delivering onto a field a5000

All files go on the SD card under `/MODS` with **DOS 8.3 names** — Sony's SD FUSE exposes only short
names: injector `A5KINJ`, loader `LOADER.SO`, mods `*.MOD`, markers `APPLY`/`MENU`, log `LOADER.LOG`.
The FUSE mount is **`noexec`**, so a plain binary on the card cannot be `execve`'d: copy `A5KINJ` to
tmpfs and `chmod +x` it to run it (a transient RAM copy; the authoritative file stays on the card). The
loader `.so`, by contrast, `dlopen`s fine straight from the card. Symbol args are firmware-1.10
`st_value`s; library bases are resolved live from `/proc/<pid>/maps`:

```
cp /android/mnt/sdcard/MODS/A5KINJ /android/a5k/inj && chmod 755 /android/a5k/inj
/android/a5k/inj $(pidof im.elf) /android/mnt/sdcard/MODS/LOADER.SO c37cd 98fc0 52f1
```

## Scope and safety

- **RAM-only, SD-only, zero-brick.** The loader maps mod code into `im.elf` with `mmap`/`mprotect` and
  writes no Sony firmware byte and nothing to NAND; the injector writes only process RAM. A full power
  cycle (warm-resume) restores the stock `im.elf`; pulling the card removes every user file. (Note: a
  short *power-save sleep* keeps DDR in self-refresh, so an injection survives it — only a lever-off or
  battery pull clears it.)
- **Thread-safe injection.** `a5kinject2` runs `dlopen` on a freshly `pthread_create`d thread, not on
  `im.elf`'s main thread: dlopen calls `malloc`, and hijacking the main thread risked a malloc-arena
  self-deadlock that froze the UI (the v1 failure). See the header of `a5kinject2.c`.
- **ASLR-aware hooks:** a hook's `pad[0]` selects the library its `target_addr` is relative to
  (0 = absolute, 1 = viewUnified2, 2 = CautionConfig); the loader adds the runtime base from
  `/proc/self/maps` before patching.
- **Feature mods:** a mod's `on(reason, api)` receives a loader API (`force_value(id, v)`,
  `force_ungray(id)`) that overrides how a *stock* menu item answers via the vtable interception the menu
  installs; the override drops when the row is switched Off. `feature_mod.c` uses it to enable the
  Wireless tab's grayed "View on TV" item (ProcId `0xAF`).
- **Not yet:** the RLC1/SMNU/TGT1/EXC1 SMOD v2 trailers; feature mods needing a non-identical **byte
  patch** at a reverse-engineered dispatcher site (the relocation + apply/revert engine is proven; such
  features need per-site RE). See [`docs/a5000/SD_LOADER_PORT.md`](../../../docs/a5000/SD_LOADER_PORT.md).

## Verification

Verified end to end **in the `sony-a5000` QEMU machine and on real hardware** (ILCE-5000, FW 1.10):
`a5kinject2` injected `mods_loader.so` into the live `im.elf` with no UI freeze (dlopen on a fresh
thread, main thread healthy throughout), the `APPLY` path ran a hook-free test mod's `on(2)` inside
`im.elf`, and the `MENU` path spliced toggle rows onto the Application tab (`menu_installed`) — all off
the SD card, nothing written to NAND. Header-validation, the default-off apply gate, and the menu-row
encoding are pinned by `tests/test_a5000_mods_loader.py` (no emulator or firmware input).
