#!/bin/sh
# Prepare app/src/main/jniLibs/armeabi for the APK:
#   - libminjrootexec.so : the bootin root-exec library (minj_rootexec.c), built with NDK
#     r10e (docker image a5k-ndk, android-9 / armeabi -- the camera runs Android 2.3.7). It
#     runs any <=255-byte command as native root through the camera's own bootin.elf; nothing
#     mod-specific. Override the build with A5K_NDK_BUILD to build without docker.
#   - libminjstart.so    : the start wrapper shell script (minj_start.sh); packing it as
#     lib*.so makes the installer extract it to the app's native library directory, where the
#     root command reads it (the 255-byte bootin command limit rules out an inline script).
set -e
here=$(cd "$(dirname "$0")/.." && pwd)
dst="$here/app/src/main/jniLibs/armeabi"
mkdir -p "$dst"
if [ -n "${A5K_NDK_BUILD:-}" ]; then
    $A5K_NDK_BUILD -s NDK_PROJECT_PATH="$here/jni/out" \
        APP_BUILD_SCRIPT="$here/jni/Android.mk" NDK_APPLICATION_MK="$here/jni/Application.mk"
    cp "$here/jni/out/libs/armeabi/libminjrootexec.so" "$dst/"
    rm -rf "$here/jni/out"
else
    docker run --rm -v "$here":/work a5k-ndk sh -c '
        set -e
        cd /work && /opt/android-ndk-r10e/ndk-build -s NDK_PROJECT_PATH=/work/jni/out \
            APP_BUILD_SCRIPT=/work/jni/Android.mk NDK_APPLICATION_MK=/work/jni/Application.mk
        mkdir -p /work/app/src/main/jniLibs/armeabi
        cp /work/jni/out/libs/armeabi/libminjrootexec.so /work/app/src/main/jniLibs/armeabi/
        rm -rf /work/jni/out
        chown -R '"$(id -u):$(id -g)"' /work/app/src/main/jniLibs'
fi
cp "$here/jni/minj_start.sh" "$dst/libminjstart.so"
md5sum "$dst/"*.so
