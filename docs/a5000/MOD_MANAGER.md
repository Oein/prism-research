# ILCE-5000 (CXD90014): the a5000 Mod Manager

Status: **built + hermetically tested + emulator-verified** (host engine, CLI and GUI; 38 offline
tests). The whole composite flow has been run end-to-end on the QEMU emulator: bring the channel up
→ push + live-inject the loader → import, inject and re-apply a mod, all over the USB ext-cmd
channel, with every payload's MD5 matching the host byte-for-byte and the loader's own log showing
it discovered and installed the test mod. A real ILCE-5000 is the remaining milestone and is not
claimed here.

The emulator run surfaced two real device facts the host-only tests could not: the camera's BusyBox
has `md5sum`/`grep`/`base64` only as `busybox <applet>` (no PATH symlinks, and no `printf` at all),
and the EXEC channel carries a NUL-terminated C string so it cannot move binary files. Both are now
handled — applet calls go through a detected `busybox ` prefix, and binary files move over a native,
length-delimited **WRITE** op (op 5) instead of base64-over-EXEC.

This is a **dedicated** a5000 Mod Manager, separate from the BIONZ X (`CXD90045`) manager in
`tools/mod_manager_gui.py` / `src/a6400/mod_manager/`. The a5000 is deliberately **not** registered
in that manager's supported lists (see `SD_LOADER_PORT.md` §3 — doing so would be a false
compatibility claim and the wrong architecture). Instead it gets its own tool on its own transport
and loader, which is exactly what that section says an honest a5000 entry would require.

## Why it is different

| | BIONZ X (a6400) manager | a5000 manager |
|---|---|---|
| Install model | **persistent**: `/etc/ld.so.preload` loader in `/setting` (NAND), auto-loads every cold boot | **none**: warm-resume + NAND forbidden, so the loader is **live-injected into `im.elf` once per power-off** |
| Transport | native USB debugger / Senser / Jiritsu (PMCA, WinUSB) | stock **MTP** ext-cmd channel (`a5kusbx`, Sony vendor ops `0x9280`/`0x9281`) — no re-enumeration, card stays mounted |
| Mod storage | `/setting` + SD | **SD card only** (`/android/mnt/sdcard/MODS`), never NAND |
| Loader | Mod Loader v2 core, 7th-tab `set_root` hook | `mods/a5000/mods_loader`, rows spliced onto the stock Application tab in-process |

The two share only the on-disk **SMOD v2** mod format (one parser, `src/a6400/mod_manager/smod.py`,
loaded standalone so the a5000 engine does not drag in the a6400 runtime).

## Pieces

| Part | Path |
|---|---|
| Camera-side channel plug-in | `mods/a5000/mod_manager/a5kusbx.c` (+ `build.sh`) |
| Host transport | `src/a5000/mod_manager/extcmd.py` |
| Host engine | `src/a5000/mod_manager/camera_service.py` |
| CLI | `src/a5000/mod_manager/cli.py` |
| GUI | `tools/a5000_mod_manager_gui.py` + `tools/a5000_mod_manager_ui/` |
| In-memory camera for tests | `src/a5000/mod_manager/testing.py` |
| Loader it manages | `mods/a5000/mods_loader` |
| On-camera bring-up app | `mods/a5000/modinject_app` |

The reverse engineering behind the ext-cmd channel (USB stack, the ext-cmd service, the activation
window, and why this mechanism over five alternatives) is in the a5000 CFW research notes,
`sony-a5000-custom-firmware/docs/RE/usb/0001. custom-usb-protocol-registration.md`.

## Bring-up (bootstrap)

The channel plug-in `a5kusbx.so` cannot be pushed over the channel it provides, and warm-resume
rules out a PC-only injection, so the first step is on the camera:

1. **ModInject** (`mods/a5000/modinject_app`) injects `a5kusbx.so` into the running `im.elf` with
   the thread-safe injector `a5kinject2`, and sets the EXEC opt-in:

   ```
   a5kinject2 $(pidof im.elf) /android/a5k/a5kusbx.so c37cd 98fc0 52f1
   : > /android/a5k/usbx.exec
   ```

2. The PC Mod Manager connects over USB (camera in its normal MTP mode) and from here on does
   everything over the channel:
   - **push** the injector to tmpfs (`+x`, because the FUSE card is `noexec`) and `mods_loader.so`
     to the SD card (`dlopen` works from the card);
   - **live-inject** the loader into `im.elf` with the FW 1.10 offsets `c37cd 98fc0 52f1`
     (idempotent; **re-apply** injects a fresh 8.3 soname so the loader re-reads the markers);
   - **manage mods**: list/import/remove `*.mod` on the card (DOS 8.3 names), toggle the `MENU` and
     `APPLY` markers, and read `LOADER.LOG`.

`ensure_loader` does the push-then-inject in one step. Nothing is ever written to NAND; a full power
cycle (warm-resume) leaves the camera pristine.

## Usage

CLI (emulator A5KU cable, or a real camera via pyusb):

```sh
python -m src.a5000.mod_manager.cli --socket 127.0.0.1:9900 status
python -m src.a5000.mod_manager.cli --socket 127.0.0.1:9900 \
    --injector build/a5kinject2 --loader build/mods_loader.so ensure
python -m src.a5000.mod_manager.cli list
python -m src.a5000.mod_manager.cli import A5KTEST.MOD A5KTest.mod
python -m src.a5000.mod_manager.cli menu on
python -m src.a5000.mod_manager.cli reapply
python -m src.a5000.mod_manager.cli log
```

GUI:

```sh
python tools/a5000_mod_manager_gui.py --payloads-dir build          # WebView app
python tools/a5000_mod_manager_gui.py --web --socket 127.0.0.1:9900  # headless, serve a URL
```

Build the payloads first (not committed — `*.so`/binaries are git-ignored):

```sh
mods/a5000/mods_loader/build.sh build          # mods_loader.so
mods/a5000/mods_loader/build.sh build inject    # a5kinject2 (host ptrace injector)
mods/a5000/mod_manager/build.sh build           # a5kusbx.so (for the ModInject bring-up)
```

## Security

`EXEC` on the camera is opt-in by the tmpfs flag `/android/a5k/usbx.exec`; until it exists the
channel answers `READ`/`WRITE`/`PING`/`INFO` only. While set, it runs `sh -c` as root for whoever
holds the USB cable — the ModInject bring-up sets it, and it is cleared by any power cycle. `READ`
and the binary `WRITE` (op 5) are ungated: moving files to/from the removable SD card is the
manager's purpose, and the trust boundary is the physical cable. The host↔camera link carries no
personal data.

## Tests

38 hermetic tests (`tests/test_a5000_mod_manager_{extcmd,service,cli,gui}.py`), all driven against
an in-memory camera (`FakeCable`/`FakeCamera`) — a faithful PTP + A5KX responder with a temp-dir
filesystem — so no live USB or emulator is needed (AGENTS.md: default tests take no live USB/camera).
They cover framing + the busy/retry and `0x2006`-not-attached paths, the native `WRITE` op and its
base64-EXEC fallback with md5 verify, the EXEC opt-in gate, status, push/inject/re-apply (idempotent
+ fresh-soname), mod import/remove with 8.3 names, markers, and the GUI bridge's dispatch and
security rejections.

## Emulator E2E (verified)

Run on the QEMU emulator (`sony-a5000-custom-firmware/packages/emulator`, `build-linux-hot` QEMU with
`usb-socket`). Two things the firmware needs that are worth recording for the hardware run:

- **VBUS at boot.** The USB gadget only pulls up (enumerates as MTP `054c:08d3`) when a cable is
  present while the firmware runs its boot-time USB init. Plugging after boot does not bring a dead
  gadget up; once it is up, re-plugging on the warm stack re-enumerates in ~1 s.
- **One re-plug after injecting `a5kusbx`.** A plug-in that attaches *after* the session is already
  active stays inactive until the next activation, so the host sees `0x2019` (busy) forever. Drop
  and re-raise the cable once after the bring-up injection and `a5kusbx` attaches in the fresh
  activation window; `PING`/`INFO`/`READ`/`WRITE`/`EXEC` then all answer.

With that, the full flow completed: `push_loader` moved the 461 KB injector + loader in ~4 s over the
native `WRITE` op (host MD5s matched), the mod imported (MD5 matched), `inject_loader` and a menu-on
`reapply` both reported the loader mapped, and the loader's own `LOADER.LOG` showed it discovered and
installed `A5KTEST.MOD`.

## Not yet claimed

A real ILCE-5000 run (per the standing emulator-before-device rule). The composite flow is proven on
the emulator and all mechanisms are proven on real hardware individually (live injection and the SD
loader in `SD_LOADER_PORT.md`); carrying the emulator result onto a physical body is the next step.
