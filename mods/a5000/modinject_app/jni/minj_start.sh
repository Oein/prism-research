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
# 3. Inject the prism-research payload into the running im.elf, entirely from the SD card: the
#    FUSE card is noexec, so copy the injector A5KINJ to tmpfs and exec it there; each .so is
#    dlopen'd straight from the card. Writes nothing outside tmpfs + the card.
#
#    Two payloads, both optional and idempotent (a power-save sleep keeps DDR, so an already
#    mapped .so is left alone):
#      - A5KUSBX.SO -> the Mod Manager's ext-cmd USB channel plug-in. Injecting it (and touching
#        /android/a5k/usbx.exec) brings the channel up so the PC Mod Manager can take over over
#        plain USB (it then pushes + injects the loader itself). See src/a5000/mod_manager.
#      - LOADER.SO -> the SD mod loader, for the camera-alone case (mods run with no PC).
#    Stage whichever you want on the card; at least one must be present.
# Paths default to the camera's real layout; a test harness overrides B/RUN/MODS/PROC.
B=${B:-/bin/busybox}
PATH=${PATH:-/bin:/sbin:/usr/bin:/usr/sbin}
export PATH
RUN=${RUN:-/android/a5k}
MODS=${MODS:-/android/mnt/sdcard/MODS}
PROC=${PROC:-/proc}
INJ_SD=$MODS/A5KINJ          # injector binary on the card (8.3 name)
USBX=$MODS/A5KUSBX.SO        # ext-cmd channel plug-in (Mod Manager), dlopen'd from the card
LOADER=$MODS/LOADER.SO       # SD mod loader (camera-alone), dlopen'd from the card
INJ=$RUN/inj                 # tmpfs exec copy (FUSE is noexec)
USBX_EXEC=$RUN/usbx.exec     # the channel's EXEC opt-in flag
OFFS="c37cd 98fc0 52f1"      # FW 1.10 st_values: __libc_dlopen_mode / mmap / pthread_create
CANCEL=$RUN/minj.cancel
WAIT=90
$B mkdir -p $RUN || exit 1
$B rm -f $CANCEL
exec > $RUN/minj.out 2>&1 < /dev/null
echo "minj $2"
uid() { while read k v _x; do [ "$k" = Uid: ] && { echo $v; return; }; done < $PROC/self/status; }
case "$1" in ''|*[!0-9]*) echo "minj: bad pid argument '$1' -- nothing injected"; exit 0 ;; esac
echo "minj: running as uid $(uid); waiting for the app (pid $1) to close"
i=0
while [ -d $PROC/$1 ]; do
    if [ -f $CANCEL ]; then $B rm -f $CANCEL; echo "minj: cancelled from the app -- nothing injected"; exit 0; fi
    if [ $i -ge $WAIT ]; then echo "minj: app still open after $WAIT s -- nothing injected"; exit 0; fi
    $B sleep 1
    i=$((i + 1))
done
echo "minj: app closed after ~$i s; injecting in 2 s"
$B sleep 2
if [ -f $CANCEL ]; then $B rm -f $CANCEL; echo "minj: cancelled from the app -- nothing injected"; exit 0; fi
if [ ! -f "$INJ_SD" ]; then
    echo "minj: injector $INJ_SD missing on the card -- nothing injected"
    echo "result: payload missing on the card"; echo "exit=1"; exit 0
fi
if [ ! -f "$USBX" ] && [ ! -f "$LOADER" ]; then
    echo "minj: neither $USBX nor $LOADER on the card -- nothing injected"
    echo "result: payload missing on the card"; echo "exit=1"; exit 0
fi
PID=$($B pidof im.elf)
case "$PID" in ''|*[!0-9]*) echo "minj: im.elf not found"; echo "result: im.elf not running"; echo "exit=1"; exit 0 ;; esac

# Copy the injector to tmpfs once (the FUSE card is noexec).
$B cp "$INJ_SD" "$INJ" && $B chmod 755 "$INJ" || {
    echo "minj: tmpfs copy of the injector failed"; echo "result: tmpfs copy failed"; echo "exit=1"; exit 0; }

# inject_so <card .so> <soname to match in maps> -> echoes status, returns 0 ok / 1 fail / 2 absent.
inject_so() {
    [ -f "$1" ] || { echo "minj: $1 not on the card -- skipped"; return 2; }
    if $B grep -q "$2" $PROC/$PID/maps 2>/dev/null; then
        echo "minj: im.elf pid=$PID already has $2 -- not re-injecting"; return 0
    fi
    echo "minj: injecting $2 into im.elf pid=$PID"
    "$INJ" "$PID" "$1" $OFFS
    r=$?
    n=$($B grep -c "$2" $PROC/$PID/maps 2>/dev/null)
    echo "minj: $2 injector rc=$r maps=$n"
    { [ -z "$n" ] || [ "$n" = 0 ]; } && return 1 || return 0
}

ok=0; fail=0
if [ -f "$USBX" ]; then
    if inject_so "$USBX" A5KUSBX.SO; then
        $B sh -c ": > $USBX_EXEC" && echo "minj: EXEC enabled ($USBX_EXEC) -- PC Mod Manager can connect"
        ok=$((ok + 1))
    else
        fail=$((fail + 1))
    fi
fi
if [ -f "$LOADER" ]; then
    if inject_so "$LOADER" LOADER.SO; then ok=$((ok + 1)); else fail=$((fail + 1)); fi
fi

st=$($B cut -d' ' -f3 $PROC/$PID/stat 2>/dev/null)
echo "minj: done ok=$ok fail=$fail im.elf-state=$st"
if [ $ok -gt 0 ] && [ $fail -eq 0 ]; then
    echo "result: injected (ok=$ok, im.elf state=$st)"; echo "exit=0"
else
    echo "result: inject FAILED (ok=$ok fail=$fail)"; echo "exit=1"
fi
$B sleep 1   # let the injected thread's dlopen -> loader ctor finish writing the card log
echo "--- LOADER.LOG (tail) ---"
$B tail -n 6 $MODS/LOADER.LOG 2>/dev/null
exit 0
