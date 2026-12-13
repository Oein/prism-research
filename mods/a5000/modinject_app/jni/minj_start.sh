#!/bin/sh
# ModInject start wrapper. Packed into the APK as lib/armeabi/libminjstart.so so the
# installer extracts it next to the app's native library directory; the app has the camera's
# bootin.elf run it as native root (outside the /android chroot, so Android paths are
# /android/...):
#     /bin/sh <native lib dir>/libminjstart.so <app pid> <nonce> &
#
# 1. "minj <nonce>" as the first line of tmpfs /android/a5k/minj.out tells the app the
#    command runs as root (the start is ARMED).
# 2. Wait until the app process is gone. The user leaves the app with a shutter half-press,
#    which takes the camera to its shooting screen. A cancel marker from the app (MENU) or
#    the app still open after $WAIT s ends the wrapper with nothing injected.
# 3. Inject the prism-research mod loader into the running im.elf, entirely from the SD card:
#    the FUSE card is noexec, so copy the injector A5KINJ to tmpfs and exec it there; the
#    loader .so is dlopen'd straight from the card. Writes nothing outside tmpfs + the card.
B=/bin/busybox
PATH=/bin:/sbin:/usr/bin:/usr/sbin
export PATH
RUN=/android/a5k
MODS=/android/mnt/sdcard/MODS
INJ_SD=$MODS/A5KINJ          # injector binary on the card (8.3 name)
LOADER=$MODS/LOADER.SO       # loader .so, dlopen'd straight from the card
INJ=$RUN/inj                 # tmpfs exec copy (FUSE is noexec)
OFFS="c37cd 98fc0 52f1"      # FW 1.10 st_values: __libc_dlopen_mode / mmap / pthread_create
CANCEL=$RUN/minj.cancel
WAIT=90
$B mkdir -p $RUN || exit 1
$B rm -f $CANCEL
exec > $RUN/minj.out 2>&1 < /dev/null
echo "minj $2"
uid() { while read k v _x; do [ "$k" = Uid: ] && { echo $v; return; }; done < /proc/self/status; }
case "$1" in ''|*[!0-9]*) echo "minj: bad pid argument '$1' -- nothing injected"; exit 0 ;; esac
echo "minj: running as uid $(uid); waiting for the app (pid $1) to close"
i=0
while [ -d /proc/$1 ]; do
    if [ -f $CANCEL ]; then $B rm -f $CANCEL; echo "minj: cancelled from the app -- nothing injected"; exit 0; fi
    if [ $i -ge $WAIT ]; then echo "minj: app still open after $WAIT s -- nothing injected"; exit 0; fi
    $B sleep 1
    i=$((i + 1))
done
echo "minj: app closed after ~$i s; injecting in 2 s"
$B sleep 2
if [ -f $CANCEL ]; then $B rm -f $CANCEL; echo "minj: cancelled from the app -- nothing injected"; exit 0; fi
if [ ! -f "$INJ_SD" ] || [ ! -f "$LOADER" ]; then
    echo "minj: MODS payload missing ($INJ_SD / $LOADER) -- nothing injected"
    echo "result: payload missing on the card"
    echo "exit=1"; exit 0
fi
PID=$($B pidof im.elf)
case "$PID" in ''|*[!0-9]*) echo "minj: im.elf not found"; echo "result: im.elf not running"; echo "exit=1"; exit 0 ;; esac
# Idempotent: a power-save sleep keeps the injection (DDR self-refresh), so do not re-inject.
if $B grep -q LOADER.SO /proc/$PID/maps 2>/dev/null; then
    echo "minj: im.elf pid=$PID already has LOADER.SO -- not re-injecting"
    echo "result: already injected (pid=$PID)"
    echo "exit=0"; exit 0
fi
$B cp "$INJ_SD" "$INJ" && $B chmod 755 "$INJ" || { echo "minj: tmpfs copy of the injector failed"; echo "result: tmpfs copy failed"; echo "exit=1"; exit 0; }
echo "minj: injecting LOADER.SO into im.elf pid=$PID"
"$INJ" "$PID" "$LOADER" $OFFS
rc=$?
n=$($B grep -c LOADER.SO /proc/$PID/maps 2>/dev/null)
st=$($B cut -d' ' -f3 /proc/$PID/stat 2>/dev/null)
echo "minj: injector rc=$rc maps=$n im.elf-state=$st"
if [ "$n" = 0 ] || [ -z "$n" ]; then
    echo "result: inject FAILED (maps=$n rc=$rc)"; echo "exit=1"
else
    echo "result: injected (maps=$n, im.elf state=$st)"; echo "exit=0"
fi
$B sleep 1   # let the injected thread's dlopen -> loader ctor finish writing the card log
echo "--- LOADER.LOG (tail) ---"
$B tail -n 6 $MODS/LOADER.LOG 2>/dev/null
exit 0
