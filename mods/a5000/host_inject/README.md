# a5000 host-side auto-injector (out-of-band)

`a5k_autoinject.py` re-injects the SD mod loader ([`../mods_loader`](../mods_loader/README.md)) into the
running `im.elf` **from a PC**, whenever the camera is reachable and not already injected. It is the
PC-driven counterpart of the on-camera [ModInject](../modinject_app/README.md) app.

## Why this exists (and why it is out-of-band)

The field a5000 always warm-resumes from a factory snapshot, so a live injection is cleared by every
full power-off and there is no on-device autostart (see
[`docs/a5000/SD_LOADER_PORT.md`](../../../docs/a5000/SD_LOADER_PORT.md)). The loader must therefore be
re-injected once per power-off. This tool does that over a root shell the **user** has exposed on the
camera (telnet `:23`) — the same out-of-band access used to bring the loader up by hand.

The transport is the user's, not the repository's. Unlike the `CXD90045` bodies, the a5000 has **no
in-repo camera transport** and is deliberately **not** a Mod Manager target (see
`docs/a5000/SD_LOADER_PORT.md` §3: no telnet/adb transport; no `SUPPORTED_*` entry without a verified
catalog and a hardware run). This script is only a convenience wrapper around access the user already
has. For a path that needs no PC, use the ModInject app.

## What it does each pass

1. Is the camera reachable? If not, wait.
2. Find `im.elf`; is `LOADER.SO` already mapped? If so, **hold** — do not re-inject (a power-save sleep
   keeps the injection, so this is idempotent).
3. Otherwise inject from the card: copy `A5KINJ` to tmpfs (the card's FUSE mount is `noexec`), run it
   against `im.elf`, and let it `dlopen` `LOADER.SO` straight from the card. Report `MAPS=`/`STATE=`.

Only the tmpfs exec copy and the injection touch the camera; the card `/MODS` payload (built with
[`../mods_loader/build.sh`](../mods_loader/build.sh)) persists across power cycles, so no re-staging is
needed.

## Usage

```sh
# watch and re-inject across power cycles
python3 a5k_autoinject.py --host <camera-ip>

# one check and exit (for a cron/launchd job)
python3 a5k_autoinject.py --host <camera-ip> --once
```

`--port` (default 23), `--mods-dir`, `--tmpfs`, `--offsets` (default FW 1.10 st_values for
`__libc_dlopen_mode` / `mmap` / `pthread_create`) and the poll intervals are configurable. Needs
Python's `telnetlib` (standard library through 3.12; removed in 3.13 — run on 3.12 or earlier).

## Safety

RAM-only: the tool writes only the tmpfs exec copy and performs the injection; no NAND write, no
firmware byte. A full power cycle (warm-resume) returns the camera to stock. The injector runs `dlopen`
on a fresh thread, never `im.elf`'s main/UI thread (the `a5kinject2` fix), so it cannot deadlock the UI.
Verified against the real ILCE-5000 (the loader's first bring-up was through this path).
