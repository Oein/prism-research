#!/bin/bash
# Build the a5000 SD mod loader preload .so, and (optionally) the hook-free test mod.
#   build.sh OUTDIR            -> OUTDIR/mods_loader.so
#   build.sh OUTDIR testmod    -> also OUTDIR/testmod.elf (pack with tools.research.pack_mod_v2)
#   build.sh OUTDIR inject     -> also OUTDIR/a5kinject2 (host-run ptrace injector, needs docker)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
mlv2="$repo/tools/native_camera/mlv2"
OUT=$1; WHAT=${2:-so}
if [ -n "${CLANG:-}" ]; then read -r -a CC <<<"$CLANG"; else CC=(clang); fi
LLD=${LD_LLD:-ld.lld}
mkdir -p "$OUT"

# The loader is a glibc-ARM preload .so (loaded by im.elf's own loader), but it imports no libc:
# freestanding, raw syscalls. Target a Linux ARM .so so the ELF is a valid DT_NEEDED-free DSO.
soflags=(--target=arm-linux-gnueabi -march=armv7-a -mfloat-abi=soft -mthumb -Os
         -fPIC -shared -nostdlib -fuse-ld=lld -ffreestanding -fno-stack-protector
         -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
         -Wall -Wextra -Werror -I"$mlv2")
"${CC[@]}" "${soflags[@]}" -o "$OUT/mods_loader.so" "$here/loader.c"
echo "mods_loader.so $(wc -c < "$OUT/mods_loader.so" | tr -d ' ') bytes"

if [ "$WHAT" = testmod ]; then
  # Position-independent mod linked at 0, packed later into SMOD v2 with pack_mod_v2. -fpie makes
  # data access PC-relative so the mod runs from the loader's mmap base (not its link address 0);
  # -fno-pic would emit absolute movw/movt and fault at runtime.
  modflags=(--target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -mfloat-abi=soft -Os
            -ffreestanding -fno-builtin -nostdlib -fpie -fvisibility=hidden -fno-stack-protector
            -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
            -Wall -Wextra -Werror)
  "${CC[@]}" "${modflags[@]}" -c "$here/testmod.c" -o "$OUT/testmod.o"
  "$LLD" --build-id=none -T "$mlv2/mod_v2.ld" "$OUT/testmod.o" -o "$OUT/testmod.elf"
  echo "testmod.elf built; pack: python -m tools.research.pack_mod_v2 --elf $OUT/testmod.elf \\"
  echo "  --name 'A5K Test' --on tm_on --off tm_off --bss 4 --auto-on --out A5KTest.mod"

  "${CC[@]}" "${modflags[@]}" -c "$here/feature_mod.c" -o "$OUT/feature_mod.o"
  "$LLD" --build-id=none -T "$mlv2/mod_v2.ld" "$OUT/feature_mod.o" -o "$OUT/feature_mod.elf"
  echo "feature_mod.elf built; pack: python -m tools.research.pack_mod_v2 --elf $OUT/feature_mod.elf \\"
  echo "  --name 'A5K Feature' --on fm_on --off fm_off --out A5KFeature.mod"
fi

if [ "$WHAT" = inject ]; then
  # a5kinject2 runs ON THE HOST (not the camera at build time) as a static glibc-ARM EABI binary that
  # ptrace-injects mods_loader.so into the running im.elf. It must link against the camera's own glibc
  # ABI (2.11, soft-float), so it is built with the Ubuntu 12.04 arm-linux-gnueabi gcc 4.6 toolchain in
  # the "a5k-cross" docker image. Override the compiler with A5K_INJECT_CC to build without docker.
  injcc=${A5K_INJECT_CC:-}
  injflags="-std=gnu99 -O2 -static -fno-stack-protector -Wall -o /work/a5kinject2 /work/a5kinject2.c"
  if [ -n "$injcc" ]; then
    ( cd "$here" && $injcc -std=gnu99 -O2 -static -fno-stack-protector -Wall -o "$OUT/a5kinject2" a5kinject2.c )
  else
    docker run --rm -v "$here":/src:ro -v "$OUT":/work \
      a5k-cross sh -c "cp /src/a5kinject2.c /work/ && arm-linux-gnueabi-gcc $injflags"
  fi
  echo "a5kinject2 $(wc -c < "$OUT/a5kinject2" | tr -d ' ') bytes (static ARM EABI); inject with:"
  echo "  <card>/MODS/A5KINJ copied to tmpfs + chmod +x, then:"
  echo "  ./a5kinject2 \$(pidof im.elf) /android/mnt/sdcard/MODS/LOADER.SO c37cd 98fc0 52f1"
fi
