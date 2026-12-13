# a5000 Mod Manager — camera side (`a5kusbx.so`)

This is the on-camera half of the a5000 Mod Manager. The host half is
[`src/a5000/mod_manager`](../../../src/a5000/mod_manager); the loader it manages is
[`mods/a5000/mods_loader`](../mods_loader); the bring-up app that injects it is
[`mods/a5000/modinject_app`](../modinject_app).

## What it is

`a5kusbx.so` is a Sony **ext-cmd plug-in** injected into the running `im.elf`. It registers one
free ext-cmd number (`0xA5`) with `libInfraExtCmdSvc`, so the host can reach it with the two Sony
vendor PTP operations `0x9280`/`0x9281` **while the camera stays in its stock MTP/PTP USB mode** —
no gadget change, no re-enumeration, and the SD card stays mounted in the camera (so the loader's
SD-only model keeps working). Nothing is written to flash; without this library injected the
command number simply does not exist and the camera answers `0x2006`, fully stock.

The reverse engineering that justifies the channel (the USB gadget stack, the ext-cmd service, the
timing window, and why this is the recommended mechanism over five alternatives) is in the a5000
CFW research notes: `sony-a5000-custom-firmware/docs/RE/usb/0001. custom-usb-protocol-registration.md`.
`a5kusbx.c` is vendored from there so the Mod Manager builds self-contained in this repo.

## Protocol (A5KX)

Inside the ext-cmd buffers (≤ 64 KiB per transfer):

```
request  : u32 'A5KX', u16 op, u16 flags, u32 seq, u32 len, <len bytes>
response : u32 'A5KX', u16 op, s16 status, u32 seq, u32 len, <len bytes>
ops      : 1 PING (echo + identity), 2 READ (u32 off, u32 max, path\0),
           3 EXEC (cmd\0; only when /android/a5k/usbx.exec exists), 4 INFO (counters),
           5 WRITE (u32 off, u32 flags [bit0=truncate], path\0, <data>)
```

The host (`src/a5000/mod_manager/extcmd.py`) pushes files with the binary `WRITE` op, pulls
files/logs with `READ`, and runs the live-injection on `EXEC`. `WRITE` is length-delimited, so it
moves binary payloads the EXEC channel cannot (its command is a NUL-terminated C string, and the
camera's BusyBox has no `base64`/`printf`); it and `READ` are ungated, since moving files to/from the
removable SD card is the manager's job. `EXEC` is **opt-in**: it does nothing until
`/android/a5k/usbx.exec` exists, because it runs `sh -c` as root for whoever holds the cable.

## Build

```sh
mods/a5000/mod_manager/build.sh OUTDIR          # OUTDIR/a5kusbx.so  (glibc ARM, docker a5k-cross)
A5K_USBX_CC=arm-linux-gnueabi-gcc build.sh OUT   # or without docker
```

Unlike the freestanding `mods_loader.so`, this plug-in uses libc (`dlsym`) and `libpthread`, so it
is a normal glibc ARM shared object. The build is not committed (`*.so` is git-ignored repo-wide);
build it from source.

## Bring-up

`a5kusbx.so` cannot be pushed over the channel it provides, so it is injected on the camera by the
ModInject app with the same thread-safe injector as the loader:

```
a5kinject2 $(pidof im.elf) /android/a5k/a5kusbx.so c37cd 98fc0 52f1
: > /android/a5k/usbx.exec        # enable EXEC so the Mod Manager can manage mods
```

After that the host Mod Manager pushes the injector + loader and runs the live injection over USB,
then lists/imports mods and toggles the `MENU`/`APPLY` markers. See `src/a5000/mod_manager`.

## Status

Built and **emulator-verified end-to-end**: the whole flow (bring up channel → push injector+loader
over the native `WRITE` op → live-inject → import/inject/re-apply a mod) ran on the QEMU emulator
with all payload MD5s matching and the loader's log confirming it installed the test mod. See
`docs/a5000/MOD_MANAGER.md` for the run and the two firmware notes it depends on (VBUS-at-boot, one
re-plug for a late attach). Real-device verification on an ILCE-5000 is the remaining milestone.
