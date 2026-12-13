/*
 * a5kusbx.so - a custom USB command channel for the a5000 CFW, as a Sony "ext-cmd" plug-in.
 *
 * Injected into im.elf (a5kinject, like a5kinproc.so / a5kresync.so). It registers ONE new
 * ext-cmd number (A5KX_CMD) with im.elf's ext-cmd dispatcher (libInfraExtCmdSvc, OSAL queue
 * 0xE18246) exactly the way the stock plug-ins do (libInfraScalarExtCmdPlugIn = cmd 5). The stock
 * transports then carry it with no gadget change and no re-enumeration:
 *   MTP / PTP mode  : vendor ops 0x9280 SonyDiExtCmd_write [cmd] + 0x9281 SonyDiExtCmd_read [cmd]
 *   Mass-storage    : SCSI CDB 0x7A <cmd LE32> (write data phase, then read data phase)
 * i.e. the same wire format as Sony-PMCA-RE's sendSonyExtCommand(). Nothing is written to flash;
 * without this library loaded the command number simply does not exist (stock behaviour).
 *
 * This is the camera side of the a5000 Mod Manager (src/a5000/mod_manager): the Mod Manager's
 * on-camera bring-up (mods/a5000/modinject_app) injects this .so into im.elf with the same
 * thread-safe injector as the loader -- a5kinject2 (mods/a5000/mods_loader), e.g.
 *   a5kinject2 $(pidof im.elf) /android/a5k/a5kusbx.so c37cd 98fc0 52f1
 * Once it is attached the host (src/a5000/mod_manager/extcmd.py) drives it over plain MTP. The
 * reverse engineering that justifies this channel lives in the a5000 CFW research notes
 * (sony-a5000-custom-firmware docs/RE/usb/0001. custom-usb-protocol-registration.md), from which
 * this source is vendored so the Mod Manager builds self-contained in this repo.
 *
 * Plug-in protocol with ExtCmdSvc (all OSAL sync messages, 84 bytes = 21 words, sender queue id in
 * the word before the payload):
 *   us  -> svc  0x20000001 ATTACH     [2]=our queue [4]=cmd(u16) [5]=in-buffer size [6]=out size
 *                                     reply [1]=0 ok, [3]=handle
 *   svc -> us   0x30000001 START_EVT  (transport activated) -> we arm a receive
 *   us  -> svc  0x20000002 REQ_XFER   [3]=handle [4]=dir (0 host->camera, 0x80 camera->host)
 *                                     [5]=buffer [7]=size [8]=timeout ms (0 = none); reply [1]
 *   svc -> us   0x21000002 XFER_CMP   [4]=dir [9]=status (0 ok) [10]=actual bytes
 *   svc -> us   0x10000002 FINALIZE   only for IMDB-listed plug-ins, so not for us: the end of a
 *                                     session is seen as the svc queue losing its sync receiver
 *                                     (osal_stat_msgq), and we attach again in the next session
 *
 * Timing: the svc exists only during a USB session. ATTACH must land after the transport has
 * registered and before it is activated (START_EVT); a late attach stays inactive until the next
 * plug. The watcher polls every 50 ms (the window measured 130-185 ms in the emulator).
 *
 * Our own payload format inside the ext-cmd buffers ("A5KX"):
 *   request : u32 magic 'A5KX', u16 op, u16 flags, u32 seq, u32 len, len bytes
 *   response: u32 magic 'A5KX', u16 op, s16 status, u32 seq, u32 len, len bytes
 *   ops     : 1 PING (echo + identity), 2 READ (u32 off, u32 max, path\0), 3 EXEC (cmd\0; only
 *             when /android/a5k/usbx.exec exists), 4 INFO (attach/session counters),
 *             5 WRITE (u32 off, u32 flags [bit0=truncate], path\0, data; length-delimited so the
 *             data is binary-safe -- unlike EXEC, whose cmd is a NUL-terminated C string)
 *
 * Logs: /android/a5k/usbx.log (tmpfs). Build: see Makefile (docker image a5k-cross).
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define A5KX_CMD        0xA5u          /* our ext-cmd number (stock uses 0..6 and 0x23) */
#define A5KX_MAGIC      0x584B3541u    /* "A5KX" little endian */
#define EXTCMDSVC_Q     0xE18246u      /* libInfraExtCmdSvc sync queue (ExtCmdSvc ctor) */
#define BUF_SIZE        0x10000u       /* in/out buffer; MSC transport caps one transfer at 64 KiB */
#define OUR_DOMAIN      0x5A           /* OSAL domain of our dynamic queue id */
#define COOKIE          0x41354B58u

#define M_ATTACH        0x20000001
#define M_REQ_XFER      0x20000002
#define M_XFER_CMP      0x21000002
#define M_START_EVT     0x30000001
#define M_PLUGIN_INIT   0x10000001
#define M_FINALIZE      0x10000002

#define LOG_PATH  "/android/a5k/usbx.log"
#define EXEC_FLAG "/android/a5k/usbx.exec"
#define STOP_FLAG "/android/a5k/usbx.stop"

typedef void (*osal_cb_t)(void *msg, void *user, void *q);
static int (*p_dynamic_id)(int, int, unsigned *);
static int (*p_reg_sync_cb)(unsigned, void **, osal_cb_t, void *);
static int (*p_valloc)(unsigned, void **, unsigned, int);
static int (*p_snd_sync)(unsigned, void *);
static int (*p_free)(unsigned, void *);
static int (*p_stat)(unsigned, uint32_t *);

/* osal_stat_msgq out[3] = 1 when a sync receiver is registered on the queue: a silent way to see
   whether ExtCmdSvc (created per USB session) is alive. */
static int svc_alive(void)
{
    uint32_t st[4] = { 0, 0, 0, 0 };
    return p_stat(EXTCMDSVC_Q, st) == 0 && st[3] == 1;
}

static unsigned g_q;                 /* our queue id */
static void *g_rec;
static volatile int g_attached;      /* 1 while ExtCmdSvc knows our cmd */
static volatile uint32_t g_handle;
static unsigned char *g_in, *g_out;
static volatile unsigned g_nattach, g_nstart, g_nreq, g_nfinal;

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static volatile int g_pending;       /* a received request waits for the worker */
static volatile unsigned g_rxlen;

static void ulog(const char *fmt, ...)
{
    char b[400];
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    int n = snprintf(b, sizeof b, "%5ld.%03ld ", (long)ts.tv_sec, ts.tv_nsec / 1000000L);
    va_list ap; va_start(ap, fmt); n += vsnprintf(b + n, sizeof b - n - 1, fmt, ap); va_end(ap);
    if (n > (int)sizeof b - 2) n = sizeof b - 2;
    b[n++] = '\n';
    int fd = open(LOG_PATH, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) { (void)!write(fd, b, n); close(fd); }
}

static int exists(const char *p) { struct stat st; return stat(p, &st) == 0; }

static void msleep(unsigned ms) { struct timespec t = { ms / 1000, (ms % 1000) * 1000000L }; nanosleep(&t, 0); }

/* One synchronous message to ExtCmdSvc. Copies the reply back into w[]. */
static int svc_send(uint32_t w[21])
{
    void *m = 0;
    int rc = p_valloc(EXTCMDSVC_Q, &m, 84, 1);
    if (rc || !m) return rc ? rc : -1;
    memcpy(m, w, 84);
    ((uint32_t *)m)[-1] = g_q;               /* sender id (what the stock plug-ins put there) */
    rc = p_snd_sync(EXTCMDSVC_Q, m);
    memcpy(w, m, 84);
    p_free(EXTCMDSVC_Q, m);
    return rc;
}

static int req_xfer(int dir, void *buf, unsigned size, unsigned tmo_ms)
{
    uint32_t w[21]; memset(w, 0, sizeof w);
    w[0] = M_REQ_XFER; w[2] = g_q; w[3] = g_handle; w[4] = dir;
    w[5] = (uint32_t)(uintptr_t)buf; w[7] = size; w[8] = tmo_ms; w[20] = COOKIE;
    int rc = svc_send(w);
    g_nreq++;
    if (rc || w[1]) { ulog("REQ_XFER dir=0x%x size=%u: osal rc=%d status=%d", dir, size, rc, (int)w[1]); return -1; }
    return 0;
}

static int arm_receive(void) { memset(g_in, 0, 32); return req_xfer(0, g_in, BUF_SIZE, 0); }

/* ---- the A5KX request handlers (run in our worker thread) ---- */
static unsigned put_resp(uint16_t op, int16_t st, uint32_t seq, unsigned len)
{
    uint32_t *h = (uint32_t *)g_out;
    h[0] = A5KX_MAGIC; h[1] = op | ((uint32_t)(uint16_t)st << 16); h[2] = seq; h[3] = len;
    return 16 + len;
}

static unsigned do_exec(const char *cmd, unsigned char *out, unsigned cap)
{
    int p[2];
    if (pipe(p)) return snprintf((char *)out, cap, "pipe: %s", strerror(errno));
    pid_t pid = vfork();
    if (pid == 0) {
        dup2(p[1], 1); dup2(p[1], 2); close(p[0]); close(p[1]);
        execl("/bin/sh", "sh", "-c", cmd, (char *)0);
        _exit(127);
    }
    close(p[1]);
    if (pid < 0) { close(p[0]); return snprintf((char *)out, cap, "vfork: %s", strerror(errno)); }
    unsigned n = 0;
    struct timespec t0; clock_gettime(CLOCK_MONOTONIC, &t0);
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    for (;;) {
        ssize_t r = read(p[0], out + n, cap - n);
        if (r > 0) { n += r; if (n >= cap) break; continue; }
        if (r == 0) break;
        struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
        if (t.tv_sec - t0.tv_sec > 8) { kill(pid, SIGKILL); break; }   /* the host waits ~10 s */
        msleep(20);
    }
    close(p[0]);
    waitpid(pid, 0, WNOHANG);                 /* im.elf may reap it itself; ignore ECHILD */
    return n;
}

static unsigned handle_request(unsigned rxlen)
{
    const uint32_t *h = (const uint32_t *)g_in;
    unsigned char *pl = g_out + 16;
    unsigned cap = BUF_SIZE - 16;
    if (rxlen < 16 || h[0] != A5KX_MAGIC) {
        ulog("bad request: rxlen=%u magic=%08x", rxlen, rxlen >= 4 ? h[0] : 0);
        return put_resp(0, -1, 0, 0);
    }
    uint16_t op = h[1] & 0xffff;
    uint32_t seq = h[2], len = h[3];
    if (len > rxlen - 16) len = rxlen - 16;
    const unsigned char *rq = g_in + 16;
    switch (op) {
    case 1: {                                 /* PING: echo the payload after an identity line */
        int n = snprintf((char *)pl, cap, "a5kusbx pid=%d cmd=0x%x attach=%u start=%u echo=",
                         (int)getpid(), A5KX_CMD, g_nattach, g_nstart);
        if (len > cap - n) len = cap - n;
        memcpy(pl + n, rq, len);
        ulog("PING seq=%u len=%u", seq, len);
        return put_resp(op, 0, seq, n + len);
    }
    case 2: {                                 /* READ: u32 offset, u32 max, path */
        if (len < 9) return put_resp(op, -22, seq, 0);
        uint32_t off = ((const uint32_t *)rq)[0], max = ((const uint32_t *)rq)[1];
        char path[256]; unsigned pl_len = len - 8 < sizeof path - 1 ? len - 8 : sizeof path - 1;
        memcpy(path, rq + 8, pl_len); path[pl_len] = 0;
        if (max > cap) max = cap;
        int fd = open(path, O_RDONLY);
        if (fd < 0) { ulog("READ %s: %s", path, strerror(errno)); return put_resp(op, -errno, seq, 0); }
        ssize_t r = pread(fd, pl, max, off);
        int e = errno; close(fd);
        ulog("READ %s off=%u max=%u -> %d", path, off, max, (int)r);
        if (r < 0) return put_resp(op, -e, seq, 0);
        return put_resp(op, 0, seq, (unsigned)r);
    }
    case 3: {                                 /* EXEC (opt-in) */
        if (!exists(EXEC_FLAG)) { ulog("EXEC refused (no %s)", EXEC_FLAG); return put_resp(op, -1, seq, 0); }
        char cmd[1024]; unsigned cl = len < sizeof cmd - 1 ? len : sizeof cmd - 1;
        memcpy(cmd, rq, cl); cmd[cl] = 0;
        unsigned n = do_exec(cmd, pl, cap);
        ulog("EXEC '%s' -> %u bytes", cmd, n);
        return put_resp(op, 0, seq, n);
    }
    case 4: {
        int n = snprintf((char *)pl, cap, "attached=%d handle=%08x queue=%08x attach=%u start=%u req=%u final=%u",
                         g_attached, g_handle, g_q, g_nattach, g_nstart, g_nreq, g_nfinal);
        return put_resp(op, 0, seq, n);
    }
    case 5: {                                 /* WRITE: u32 offset, u32 flags, path\0, data */
        if (len < 9) return put_resp(op, -22, seq, 0);
        uint32_t off = ((const uint32_t *)rq)[0], flags = ((const uint32_t *)rq)[1];
        const unsigned char *p = rq + 8, *end = rq + len;
        const unsigned char *nul = memchr(p, 0, end - p);
        if (!nul) return put_resp(op, -22, seq, 0);        /* path not NUL-terminated */
        char path[256]; unsigned pl_len = (unsigned)(nul - p) < sizeof path - 1 ? (unsigned)(nul - p) : sizeof path - 1;
        memcpy(path, p, pl_len); path[pl_len] = 0;
        const unsigned char *data = nul + 1; unsigned dlen = end - data;
        int oflags = O_WRONLY | O_CREAT | ((flags & 1) ? O_TRUNC : 0);
        int fd = open(path, oflags, 0644);
        if (fd < 0) { ulog("WRITE %s: %s", path, strerror(errno)); return put_resp(op, -errno, seq, 0); }
        ssize_t w = dlen ? pwrite(fd, data, dlen, off) : 0;
        int e = errno; close(fd);
        ulog("WRITE %s off=%u len=%u -> %d", path, off, dlen, (int)w);
        if (w < 0) return put_resp(op, -e, seq, 0);
        return put_resp(op, 0, seq, snprintf((char *)pl, cap, "%ld", (long)w));
    }
    default:
        return put_resp(op, -38, seq, 0);
    }
}

/* ---- OSAL callback: runs in the sender's (ExtCmdSvc's) thread; keep it short ---- */
static void on_msg(void *msg, void *user, void *q)
{
    uint32_t *m = (uint32_t *)msg;
    (void)user; (void)q;
    switch (m[0]) {
    case M_START_EVT:
        g_nstart++;
        ulog("START_EVT handle=%08x -> arm receive", m[3]);
        if (m[3]) g_handle = m[3];
        arm_receive();
        break;
    case M_XFER_CMP:
        if (m[4] == 0) {                      /* host -> camera data arrived */
            ulog("XFER_CMP rx status=%d actual=%u", (int)m[9], m[10]);
            if ((int)m[9] != 0) { arm_receive(); break; }
            pthread_mutex_lock(&g_mu);
            g_rxlen = m[10]; g_pending = 1;
            pthread_cond_signal(&g_cv);
            pthread_mutex_unlock(&g_mu);
        } else {                              /* response sent (or timed out): re-arm */
            ulog("XFER_CMP tx status=%d actual=%u", (int)m[9], m[10]);
            arm_receive();
        }
        break;
    case M_FINALIZE:                          /* not sent to non-IMDB plug-ins; kept for safety */
        g_nfinal++;
        ulog("FINALIZE received");
        g_attached = 0; g_handle = 0;
        break;
    case M_PLUGIN_INIT:
        ulog("PLUGIN_INIT (unexpected for a non-IMDB plug-in)");
        m[1] = 0;
        break;
    default:
        ulog("msg %08x ignored", m[0]);
    }
}

static int attach(int quiet)
{
    uint32_t w[21]; memset(w, 0, sizeof w);
    w[0] = M_ATTACH; w[2] = g_q; w[4] = A5KX_CMD; w[5] = BUF_SIZE; w[6] = BUF_SIZE; w[20] = COOKIE;
    int rc = svc_send(w);
    if (rc == -1020) {                         /* 0xfffffc04: ExtCmdSvc queue has no receiver = no USB session */
        if (!quiet) ulog("ATTACH: ext-cmd service not running (osal %d); polling", rc);
        return 1;
    }
    ulog("ATTACH cmd=0x%x: osal rc=%d status=%d handle=%08x", A5KX_CMD, rc, (int)w[1], w[3]);
    if (rc || w[1]) return -1;
    g_handle = w[3]; g_attached = 1; g_nattach++;
    /* A receive is accepted only once the transport is activated (plug-in state 0). If the
       activation already happened, START_EVT will not come again in this USB session. */
    if (arm_receive() == 0) ulog("receive armed right after attach (late attach)");
    else ulog("attached before activation: waiting for START_EVT");
    return 0;
}

/* The ext-cmd service (libInfraExtCmdSvc) is created per USB session: its sync queue has no
   receiver while the cable is out. Poll every 50 ms so that we attach in the window between
   the service start and the transport activation. */
static void *watcher(void *arg)
{
    (void)arg;
    int quiet = 0, fails = 0;
    for (;;) {
        if (exists(STOP_FLAG)) { ulog("stop flag: watcher idle"); return 0; }
        int alive = svc_alive();
        if (!g_attached && alive) {
            int r = attach(quiet);
            if (r == 1) quiet = 1;
            else if (r < 0) { if (++fails > 20) msleep(2000); }
            else { quiet = 0; fails = 0; }
        } else if (g_attached && !alive) {
            ulog("ext-cmd service gone (USB session over)");
            g_attached = 0; g_handle = 0; quiet = 0; fails = 0;
        }
        msleep(alive && g_attached ? 500 : 50);
    }
}

static void *worker(void *arg)
{
    (void)arg;
    for (;;) {
        pthread_mutex_lock(&g_mu);
        while (!g_pending) pthread_cond_wait(&g_cv, &g_mu);
        unsigned rx = g_rxlen; g_pending = 0;
        pthread_mutex_unlock(&g_mu);
        unsigned n = handle_request(rx);
        if (req_xfer(0x80, g_out, n, 10000) != 0) arm_receive();
    }
    return 0;
}

static int is_im_elf(void)
{
    char c[32] = ""; int fd = open("/proc/self/comm", O_RDONLY);
    if (fd < 0) return 0;
    int r = read(fd, c, sizeof c - 1); close(fd);
    while (r > 0 && (c[r - 1] == '\n' || c[r - 1] == ' ')) r--;
    c[r > 0 ? r : 0] = 0;
    return !strcmp(c, "im.elf");
}

__attribute__((constructor)) static void a5kusbx_init(void)
{
    if (!is_im_elf()) return;
    p_dynamic_id  = dlsym(RTLD_DEFAULT, "osal_dynamic_id");
    p_reg_sync_cb = dlsym(RTLD_DEFAULT, "osal_reg_sync_msg_queue_cb");
    p_valloc      = dlsym(RTLD_DEFAULT, "osal_valloc_msg_wait");
    p_snd_sync    = dlsym(RTLD_DEFAULT, "osal_snd_sync_msg");
    p_free        = dlsym(RTLD_DEFAULT, "osal_free_msg");
    p_stat        = dlsym(RTLD_DEFAULT, "osal_stat_msgq");
    if (!p_dynamic_id || !p_reg_sync_cb || !p_valloc || !p_snd_sync || !p_free || !p_stat) { ulog("OSAL symbols missing"); return; }
    g_in = malloc(BUF_SIZE); g_out = malloc(BUF_SIZE);
    if (!g_in || !g_out) { ulog("no memory"); return; }
    int rc = p_dynamic_id(0x29, OUR_DOMAIN, &g_q);          /* same op ExtCmdSvc uses for a local queue */
    if (rc) { ulog("osal_dynamic_id rc=%d", rc); return; }
    rc = p_reg_sync_cb(g_q, &g_rec, on_msg, 0);
    ulog("a5kusbx loaded in im.elf pid %d: queue %08x reg rc=%d, cmd 0x%x", (int)getpid(), g_q, rc, A5KX_CMD);
    if (rc) return;
    pthread_t t; pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    pthread_create(&t, &a, worker, 0);
    pthread_create(&t, &a, watcher, 0);
}
