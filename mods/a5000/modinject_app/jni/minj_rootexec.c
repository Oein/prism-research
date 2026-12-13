/*
 * libminjrootexec.so -- run one shell command as native root on the Sony a5000.
 *
 * Mechanism: the native process bootin.elf (root, outside the /android chroot) waits on the OSAL
 * message queue 0x94020A. A message whose first word is 0x940005 carries a command line
 * after that word; bootin hands it to system() (its handler at 0x9B20 copies at most
 * 256 bytes). im.elf uses the same message to start its type-0x40000001 helper scripts.
 * The Android side of the camera ships its own libosal_uipc.so (/system/lib, bionic),
 * which sends OSAL messages through /dev/uipc. This library loads it with dlopen() and
 * posts that one message. Nothing else: no file is written, no setting is touched.
 *
 * bootin runs system() inside its message loop, so the command must return at once:
 * callers put long work in the background ("( ... ) &").
 *
 * Own implementation of a publicly documented mechanism (OpenMemories-Tweak uses the
 * same queue and command code); no third-party code is included here.
 */
#include <jni.h>
#include <dlfcn.h>
#include <string.h>

#define BOOTIN_QUEUE    0x0094020A  /* bootin.elf receive queue */
#define BOOTIN_CMD_EXEC 0x00940005  /* "run the command line that follows" */
#define CMD_MAX         255         /* bootin copies 256 bytes including the NUL */

/* libosal_uipc.so (camera, /system/lib) */
typedef int (*valloc_fn)(int qid, void **msg, int size, int wait);
typedef int (*snd_fn)(int qid, void *msg);
typedef int (*free_fn)(int qid, void *msg);

static void *g_lib;
static valloc_fn g_valloc;
static snd_fn g_snd;
static free_fn g_free;

/* 0 = ready; -1 = libosal_uipc.so not loadable; -2 = symbol missing */
static int load(void)
{
    if (g_valloc && g_snd)
        return 0;
    if (!g_lib)
        g_lib = dlopen("libosal_uipc.so", RTLD_NOW);
    if (!g_lib)
        return -1;
    g_valloc = (valloc_fn) dlsym(g_lib, "osal_valloc_msg_wait");
    g_snd = (snd_fn) dlsym(g_lib, "osal_snd_msg");
    g_free = (free_fn) dlsym(g_lib, "osal_free_msg");
    return (g_valloc && g_snd) ? 0 : -2;
}

JNIEXPORT jint JNICALL
Java_dev_oein_minj_RootExec_nativeProbe(JNIEnv *env, jclass clazz)
{
    (void) env; (void) clazz;
    return load();
}

/* 0 = message queued to bootin; <0 = local error (-1/-2 load, -3 too long, -4 bad arg);
 * >0 or other negative values = the OSAL error code of valloc/snd. */
JNIEXPORT jint JNICALL
Java_dev_oein_minj_RootExec_nativeExec(JNIEnv *env, jclass clazz, jstring jcmd)
{
    const char *cmd;
    size_t len;
    char *msg = 0;
    int rc;

    (void) clazz;
    rc = load();
    if (rc)
        return rc;
    if (!jcmd)
        return -4;
    cmd = (*env)->GetStringUTFChars(env, jcmd, 0);
    if (!cmd)
        return -4;
    len = strlen(cmd);
    if (len == 0 || len > CMD_MAX) {
        (*env)->ReleaseStringUTFChars(env, jcmd, cmd);
        return -3;
    }
    rc = g_valloc(BOOTIN_QUEUE, (void **) &msg, (int) (4 + len + 1), 1);
    if (rc == 0 && msg) {
        unsigned int code = BOOTIN_CMD_EXEC;
        memcpy(msg, &code, 4);
        memcpy(msg + 4, cmd, len + 1);
        rc = g_snd(BOOTIN_QUEUE, msg);
        if (rc != 0 && g_free)
            g_free(BOOTIN_QUEUE, msg);  /* not queued: give the buffer back */
        /* queued: the receiver frees it */
    } else if (rc == 0) {
        rc = -5;
    }
    (*env)->ReleaseStringUTFChars(env, jcmd, cmd);
    return rc;
}
