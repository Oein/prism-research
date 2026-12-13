#!/bin/bash
# Build the camera side of the a5000 Mod Manager: a5kusbx.so, the ext-cmd USB channel plug-in
# injected into im.elf (the host side is src/a5000/mod_manager).
#
#   build.sh OUTDIR          -> OUTDIR/a5kusbx.so
#
# Unlike the freestanding mods_loader.so, a5kusbx.so uses libc (dlsym) and libpthread, so it is a
# normal glibc ARM shared object built with the camera's toolchain. By default it builds in the
# "a5k-cross" docker image (Ubuntu 12.04 arm-linux-gnueabi gcc, the camera's glibc 2.11 ABI);
# override the compiler with A5K_USBX_CC to build without docker.
#
# A running im.elf keeps a loaded copy by soname: give a rebuilt copy a new NAME= to re-inject it
# (the thread-safe injector a5kinject2 skips a soname already mapped).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
OUT=$1
NAME=${NAME:-a5kusbx}
mkdir -p "$OUT"

cflags="-std=gnu99 -O2 -fPIC -Wall -Wextra -Wno-unused-parameter -fno-stack-protector \
-march=armv7-a -mthumb -mfpu=vfpv3-d16 -mfloat-abi=softfp"
ldflags="-shared -Wl,--hash-style=sysv -Wl,-soname,$NAME.so"

if [ -n "${A5K_USBX_CC:-}" ]; then
  ( cd "$here" && $A5K_USBX_CC $cflags $ldflags -o "$OUT/$NAME.so" a5kusbx.c -ldl -lpthread )
else
  docker run --rm -v "$here":/src:ro -v "$OUT":/work \
    a5k-cross sh -c "cp /src/a5kusbx.c /work/ && arm-linux-gnueabi-gcc $cflags $ldflags \
      -o /work/$NAME.so /work/a5kusbx.c -ldl -lpthread && rm /work/a5kusbx.c"
fi
echo "$NAME.so $(wc -c < "$OUT/$NAME.so" | tr -d ' ') bytes (glibc ARM ext-cmd plug-in)"
echo "inject (thread-safe, like the loader):"
echo "  a5kinject2 \$(pidof im.elf) /android/a5k/$NAME.so c37cd 98fc0 52f1"
echo "then enable EXEC for the Mod Manager:  : > /android/a5k/usbx.exec"
