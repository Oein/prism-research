package dev.oein.minj;

/**
 * One-shot native-root command through the camera's own bootin.elf (libminjrootexec.so, see
 * jni/minj_rootexec.c -- it posts one OSAL message that bootin hands to system()). The command
 * runs as root in the native namespace, outside
 * the /android chroot, so Android paths are written /android/... there. Fire and forget: no
 * exit code or output comes back; the command reports through files in tmpfs
 * (/android/a5k, which the app sees as /a5k).
 */
final class RootExec {
    /** bootin copies at most 256 bytes including the NUL. */
    static final int MAX_LEN = 255;

    private static Throwable loadError;

    static {
        try {
            System.loadLibrary("minjrootexec");
        } catch (Throwable t) {
            loadError = t;
        }
    }

    private RootExec() {}

    private static native int nativeProbe();

    private static native int nativeExec(String command);

    /** null = available; otherwise a one-line reason. */
    static String probe() {
        if (loadError != null) return "libb2erootexec.so not loadable: " + loadError;
        int rc = nativeProbe();
        if (rc == 0) return null;
        if (rc == -1) return "/system/lib/libosal_uipc.so not loadable";
        return "libosal_uipc.so lacks osal_valloc_msg_wait/osal_snd_msg";
    }

    /** 0 = the message was queued to bootin; anything else = error code. */
    static int exec(String command) {
        if (loadError != null) return -100;
        return nativeExec(command);
    }

    /** The start wrapper (jni/minj_start.sh), extracted by the installer into the lib dir. */
    static final String WRAPPER = "libminjstart.so";

    /**
     * The inject start command: the wrapper script from the app's native library directory,
     * detached (bootin calls system() in its message loop, so the command must return at
     * once). The wrapper writes "minj &lt;nonce&gt;" first, waits until the app process
     * {@code pid} is gone (unless cancelled) and then injects the mod loader into im.elf
     * (jni/minj_start.sh).
     *
     * @param libDir the app's nativeLibraryDir as the app sees it (inside the chroot)
     */
    static String injectCommand(String libDir, int pid, long nonce) {
        String c = "/bin/sh /android" + libDir + "/" + WRAPPER + " " + pid + " " + nonce
                + " </dev/null >/dev/null 2>&1 &";
        if (c.length() > MAX_LEN) throw new IllegalStateException("command too long: " + c.length());
        return c;
    }

    /** Tells a waiting start wrapper to stop without injecting anything (tmpfs marker). */
    static String cancelCommand() {
        return "/bin/busybox touch /android/a5k/minj.cancel";
    }
}
