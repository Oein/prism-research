/*
 * a5kinject2.c - thread-safe ptrace .so injector for im.elf (a5000 1.10).
 *
 *   a5kinject2 <pid> <so_path> <dlopen_st> <mmap_st> <pcreate_st> \
 *              [libc_match] [libpthread_match]
 *
 * v1 (a5kinject.c) hijacked im.elf's MAIN thread to call __libc_dlopen_mode
 * directly.  dlopen calls malloc, so if the main thread held its own malloc
 * arena lock at PTRACE_ATTACH time the injected dlopen self-deadlocked and
 * froze the UI (a race: fine once, frozen next).  Running dlopen on a fresh
 * thread fixes it structurally -- a brand-new thread cannot hold any lock --
 * but that thread must have a valid glibc TLS (dlopen uses errno + malloc),
 * which a raw clone() does not give.  So v2 borrows the main thread only to:
 *   1) mmap() a small RWX region          (thin syscall wrapper, no malloc),
 *   2) POKE a trampoline + the so path into it,
 *   3) pthread_create() a real TLS thread running the trampoline,
 * then restores the main thread and detaches.  The trampoline calls
 * __libc_dlopen_mode(so, RTLD_NOW) ON THE NEW THREAD, so the main/UI thread
 * never runs dlopen and never blocks beyond the pthread_create call itself
 * (nptl allocates the thread stack with mmap, not the malloc arena).
 *
 * Symbol args are raw st_value from readelf (keep bit0): the tool clears bit0
 * for the PC and sets the CPSR Thumb bit from it.  firmware 1.10:
 *   __libc_dlopen_mode  libc       0x000c37cd (Thumb)
 *   mmap                libc       0x00098fc0 (ARM)
 *   pthread_create      libpthread 0x000052f1 (Thumb)
 * Library bases vary per boot -> resolved live from /proc/<pid>/maps.
 *
 * RAM-only, no flash writes.  On any ptrace failure it restores + detaches so
 * im.elf is never left stopped.
 *
 * Build (glibc ARM, soft-float, docker image a5k-cross = Ubuntu 12.04
 * arm-linux-gnueabi gcc 4.6):
 *   arm-linux-gnueabi-gcc -std=gnu99 -O2 -static -fno-stack-protector \
 *     -o a5kinject2 a5kinject2.c
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
#include <sys/ptrace.h>
#include <sys/wait.h>
#include <sys/types.h>

#define NREG 18
#define R_SP   13
#define R_LR   14
#define R_PC   15
#define R_CPSR 16
#define CPSR_T 0x20u

#define REGION   0x40000UL     /* RWX region: trampoline + string + thread stack headroom */
#define STR_OFF  0x100UL       /* so-path string within the region                        */
#define TID_OFF  0x200UL       /* pthread_t scratch within the region                      */

static long xp(int req, pid_t pid, void *addr, void *data, const char *w)
{
    errno = 0;
    long r = ptrace(req, pid, addr, data);
    if (r == -1 && errno)
        fprintf(stderr, "a5kinject2: ptrace(%s) failed: %s\n", w, strerror(errno));
    return r;
}

static unsigned long lib_base(pid_t pid, const char *match)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/maps", (int)pid);
    FILE *f = fopen(path, "r");
    if (!f) { perror("open maps"); return 0; }
    char line[512];
    unsigned long best = 0;
    while (fgets(line, sizeof line, f)) {
        if (!strstr(line, match)) continue;
        if (!strstr(line, "r-xp")) continue;
        unsigned long s = strtoul(line, 0, 16);
        if (!best || s < best) best = s;
    }
    fclose(f);
    return best;
}

static int poke_bytes(pid_t pid, unsigned long dst, const void *src, size_t n)
{
    const unsigned char *b = (const unsigned char *)src;
    for (size_t i = 0; i < n; i += 4) {
        unsigned long w = 0;
        size_t k = (n - i >= 4) ? 4 : (n - i);
        if (k < 4) {                     /* preserve the tail bytes already there */
            errno = 0;
            w = (unsigned long)ptrace(PTRACE_PEEKTEXT, pid, (void *)(dst + i), 0);
        }
        memcpy(&w, b + i, k);
        if (xp(PTRACE_POKETEXT, pid, (void *)(dst + i), (void *)w, "POKE") == -1)
            return -1;
    }
    return 0;
}

/* Call target(a0..a3) on the stopped thread, with up to two extra stack args, catching the return via
 * LR=0 -> SIGSEGV at pc=0.  base = a fresh set of registers to start from (keeps a sane SP/CPSR).
 * st = raw st_value (bit0 = Thumb).  Returns r0, or sets *ok=0 on failure. */
static unsigned long docall(pid_t pid, const unsigned long *base, unsigned long st,
                            unsigned long a0, unsigned long a1, unsigned long a2, unsigned long a3,
                            const unsigned long *stkargs, int nstk, int *ok)
{
    unsigned long regs[NREG];
    memcpy(regs, base, sizeof regs);
    unsigned long sp = (base[R_SP] - 0x900UL) & ~7UL;
    for (int i = 0; i < nstk; i++) {
        if (xp(PTRACE_POKETEXT, pid, (void *)(sp + 4UL * i), (void *)stkargs[i], "POKE stkarg") == -1)
            { *ok = 0; return 0; }
    }
    regs[0] = a0; regs[1] = a1; regs[2] = a2; regs[3] = a3;
    regs[R_SP]   = sp;
    regs[R_LR]   = 0;
    regs[R_PC]   = st & ~1UL;
    regs[R_CPSR] = (base[R_CPSR] & ~CPSR_T) | ((st & 1UL) ? CPSR_T : 0);
    if (xp(PTRACE_SETREGS, pid, 0, regs, "SETREGS call") == -1) { *ok = 0; return 0; }
    if (xp(PTRACE_CONT, pid, 0, 0, "CONT call") == -1) { *ok = 0; return 0; }
    int st_;
    if (waitpid(pid, &st_, 0) < 0) { perror("waitpid call"); *ok = 0; return 0; }
    if (!WIFSTOPPED(st_)) {
        fprintf(stderr, "a5kinject2: target not stopped after call (status 0x%x)\n", st_);
        *ok = 0; return 0;
    }
    unsigned long rr[NREG];
    if (xp(PTRACE_GETREGS, pid, 0, rr, "GETREGS result") == -1) { *ok = 0; return 0; }
    int sig = WSTOPSIG(st_);
    if (sig != 11 /* SIGSEGV from LR=0 */ || (rr[R_PC] & ~1UL) != 0) {
        fprintf(stderr, "a5kinject2: unexpected stop sig=%d pc=0x%lx r0=0x%lx\n", sig, rr[R_PC], rr[0]);
        /* not fatal to the restore path, but the call result is unreliable */
    }
    *ok = 1;
    return rr[0];
}

int main(int argc, char **argv)
{
    if (argc < 6) {
        fprintf(stderr, "usage: %s <pid> <so> <dlopen_st> <mmap_st> <pcreate_st> "
                        "[libc_match] [libpthread_match]\n", argv[0]);
        return 2;
    }
    pid_t pid = (pid_t)atoi(argv[1]);
    const char *so = argv[2];
    unsigned long dlopen_st  = strtoul(argv[3], 0, 16);
    unsigned long mmap_st    = strtoul(argv[4], 0, 16);
    unsigned long pcreate_st = strtoul(argv[5], 0, 16);
    const char *libc_m = argc > 6 ? argv[6] : "libc-2.11";
    const char *lpt_m  = argc > 7 ? argv[7] : "libpthread-2.11";

    unsigned long libc = lib_base(pid, libc_m);
    unsigned long lpt  = lib_base(pid, lpt_m);
    if (!libc || !lpt) {
        fprintf(stderr, "a5kinject2: base not found (libc=0x%lx libpthread=0x%lx)\n", libc, lpt);
        return 1;
    }
    unsigned long dlopen_va  = libc + (dlopen_st  & ~1UL);  /* keep for the trampoline literal (Thumb) */
    unsigned long mmap_fn    = libc + mmap_st;
    unsigned long pcreate_fn = lpt  + pcreate_st;
    unsigned long dlopen_lit = dlopen_va | 1UL;             /* Thumb bit for blx in the trampoline */
    printf("a5kinject2: pid=%d libc=0x%lx libpthread=0x%lx dlopen=0x%lx mmap=0x%lx pcreate=0x%lx\n",
           (int)pid, libc, lpt, dlopen_va, mmap_fn, pcreate_fn);

    if (xp(PTRACE_ATTACH, pid, 0, 0, "ATTACH") == -1) return 1;
    int st;
    if (waitpid(pid, &st, 0) < 0) { perror("waitpid attach"); return 1; }
    if (!WIFSTOPPED(st)) { fprintf(stderr, "not stopped after attach\n"); return 1; }

    unsigned long saved[NREG];
    if (xp(PTRACE_GETREGS, pid, 0, saved, "GETREGS") == -1) goto detach;

    int ok = 0;

    /* 1. mmap(0, REGION, PROT_RWX=7, MAP_PRIVATE|MAP_ANON=0x22, fd=-1, off=0).  6 args: fd/off on stack. */
    {
        unsigned long stk[2] = { (unsigned long)-1, 0 };
        unsigned long R = docall(pid, saved, mmap_fn, 0, REGION, 7, 0x22, stk, 2, &ok);
        if (!ok) goto restore;
        if ((long)R <= 0 || R == (unsigned long)-1) {
            fprintf(stderr, "a5kinject2: mmap failed (0x%lx)\n", R);
            goto restore;
        }
        printf("a5kinject2: region=0x%lx\n", R);

        /* 2. POKE the ARM trampoline + the so path.  The trampoline is entered by nptl as
         *    start_routine(arg) with r0=arg=so_ptr; it calls __libc_dlopen_mode(so, RTLD_NOW). */
        unsigned long tramp[6] = {
            0xe92d4000UL,   /* push {lr}          */
            0xe3a01002UL,   /* mov  r1, #2        ; RTLD_NOW (r0 = so_ptr from pthread) */
            0xe59f3004UL,   /* ldr  r3, [pc, #4]  ; -> dlopen literal at R+0x14 */
            0xe12fff33UL,   /* blx  r3            ; __libc_dlopen_mode(so, 2) */
            0xe8bd8000UL,   /* pop  {pc}          ; return -> thread exits cleanly */
            dlopen_lit      /* .word dlopen|1 */
        };
        if (poke_bytes(pid, R, tramp, sizeof tramp) == -1) goto restore;
        size_t sl = strlen(so) + 1;
        if (poke_bytes(pid, R + STR_OFF, so, sl) == -1) goto restore;

        /* 3. pthread_create(&tid=R+TID_OFF, attr=0, start=R (ARM), arg=R+STR_OFF). */
        unsigned long rc = docall(pid, saved, pcreate_fn, R + TID_OFF, 0, R, R + STR_OFF, 0, 0, &ok);
        if (!ok) goto restore;
        printf("a5kinject2: pthread_create rc=%ld (0=ok)\n", (long)rc);
    }

restore:
    xp(PTRACE_SETREGS, pid, 0, saved, "SETREGS restore");
detach:
    xp(PTRACE_DETACH, pid, 0, 0, "DETACH");
    printf("a5kinject2: detached\n");
    return 0;
}
