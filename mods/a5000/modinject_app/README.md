# ModInject: on-camera mod-loader injector (a5000)

A small Android app for the Sony a5000 (package `dev.oein.minj`, label **ModInject** in
MENU → Application → Application List). It injects, into the running `im.elf` **with no computer**
and entirely from the SD card, either or both of:

- the SD mod loader ([`../mods_loader`](../mods_loader/README.md)) — the **camera-alone** case: mods
  run with no PC; and/or
- the Mod Manager's ext-cmd USB channel plug-in ([`../mod_manager`](../mod_manager/README.md),
  `A5KUSBX.SO`) — the **bring-up** for the PC [a5000 Mod Manager](../../../docs/a5000/MOD_MANAGER.md):
  once it is injected (and `/android/a5k/usbx.exec` set) the PC manager connects over plain USB and
  takes over (it pushes + injects the loader itself).

This is the single on-camera step the rest of the Mod Manager builds on: warm-resume rules out a
PC-only injection, so a human arms it once per power-off.

Why an app: the field a5000 always warm-resumes from a factory snapshot, so a live RAM
injection is cleared by every full power-off and `/sbin/init` never re-runs an on-device
autostart — there is no fully-automatic boot hook that does not write NAND. Live injection is
the robust path, but it needs root and a running `im.elf`. This app provides both from the
camera itself: it posts one command to the camera's own `bootin.elf` over its OSAL message
queue (`0x94020A`, command `0x940005` → `system()`), the documented root path (the same queue
OpenMemories-Tweak uses; `jni/minj_rootexec.c` is this project's own implementation, no
third-party code). It needs no PC and no OpenMemories-Tweak.

## SD card payload (`/MODS`, DOS 8.3 names)

Build these with [`../mods_loader/build.sh`](../mods_loader/build.sh) and copy them to the card:

| card file | what | from |
|---|---|---|
| `A5KINJ` | the ptrace injector (static ARM) — **required** | `mods_loader/build.sh OUTDIR inject` → `a5kinject2` |
| `A5KUSBX.SO` | Mod Manager channel plug-in (bring-up) — optional | `mod_manager/build.sh OUTDIR` → `a5kusbx.so` |
| `LOADER.SO` | the SD mod loader (camera-alone) — optional | `mods_loader/build.sh OUTDIR` → `mods_loader.so` |
| `*.MOD` | one or more SMOD v2 mods | `pack_mod_v2` |
| `MENU` or `APPLY` | optional mode marker | empty file (see the loader README) |

`A5KINJ` plus at least one of `A5KUSBX.SO` / `LOADER.SO` is required. Injecting `A5KUSBX.SO` also
creates `/android/a5k/usbx.exec`, which is the ext-cmd channel's EXEC opt-in — that is what lets the
PC Mod Manager manage mods. `MENU` = toggle rows in Sony's MENU; `APPLY` = auto-apply; neither =
discover-only. The loader writes its log to `/MODS/LOADER.LOG` on the card. Nothing is written to
NAND.

## Use

1. Card with a valid `/MODS` payload in the camera.
2. MENU → Application → Application List → **ModInject**. The screen shows: card present?,
   payload valid? (`A5KINJ`, `LOADER.SO`, mod count, mode), root path available?, and the last
   inject result.
3. **Centre** arms the inject: the start wrapper runs as root and waits. The screen says ARMED.
4. **Half-press the shutter.** The camera leaves the app for its shooting screen; the wrapper
   then copies `A5KINJ` to tmpfs (the FUSE card is `noexec`), runs it against `im.elf`, and
   `dlopen`s each staged `.so` (`A5KUSBX.SO`, then `LOADER.SO`) straight from the card. It is
   idempotent — a `.so` already mapped (a power-save sleep keeps it) is not re-injected.
5. Open the app again to see the result (`exit 0` = injected or already injected). For a `MENU`
   payload, open Sony's MENU → Application tab to see the mod rows. If you staged `A5KUSBX.SO`, the
   USB channel is now up — connect the PC Mod Manager (`src/a5000/mod_manager`).

**MENU** closes the app (or cancels an armed inject). With no card or an invalid payload the app
offers no inject and the camera stays stock. A full power cycle (warm-resume) clears the
injection and returns the camera to pure stock; pulling the card removes every file.

## Build

```sh
./jni/build.sh                      # jniLibs: libminjrootexec.so (NDK r10e, docker a5k-ndk)
                                    #          + libminjstart.so (= jni/minj_start.sh)
./gradlew :app:assembleRelease      # needs local.properties: sdk.dir=<Android SDK>
# -> app/build/outputs/apk/release/modinject-release-minj-1.apk (debug-signed; PMCA accepts it)
```

Set `A5K_NDK_BUILD=<path to ndk-build>` to build the native lib without docker. `minSdk`/
`targetSdk` 10 (the camera runs Android 2.3.7). No permissions. The start wrapper is a shell
script packed as `lib/armeabi/libminjstart.so` so the installer extracts it to the app's native
library directory, where the root command reads it (the 255-byte `bootin` command limit rules
out an inline script).

## Install

Install `modinject-release-minj-1.apk` the same way as any PMCA (PlayMemories Camera App) for
this camera. It appears as **ModInject** in the Application List.

## Scope and safety

- RAM-only, SD-only: the app posts one root command; the wrapper writes only tmpfs
  (`/android/a5k`) and reads the card. The injection itself is RAM-only (`a5kinject2` → `dlopen`
  on a fresh thread; see the loader README). No Sony firmware byte and no NAND write. A full
  power cycle = stock.
- The injector runs `dlopen` on a freshly created thread, never `im.elf`'s main/UI thread, so it
  cannot deadlock the UI (the `a5kinject2` fix).
- Verified: the inject wrapper (`jni/minj_start.sh`) was run as root in the `sony-a5000`
  emulator against the live `im.elf` — loader injected (`maps=7`, `im.elf` state `S`), and the
  idempotent branch skipped a second inject. The native root lib exports the matching JNI
  symbols (`Java_dev_oein_minj_RootExec_*`). The app's arm → shutter → ExitCompleted plumbing
  and the `bootin` root path are a documented, emulator-measured mechanism. Final on-camera APK
  install + run is a device step.
