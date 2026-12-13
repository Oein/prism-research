/* Hook-free SMOD v2 test mod for the a5000 mods_loader verification. Body-agnostic: it has no
 * firmware addresses and no hooks, so it is valid on any body. on(2) appends one line to
 * /android/mnt/sdcard/MODS/LOADER.LOG and bumps a counter in the mod's own bss. Proves the loader read
 * the mod from the card, verified it and ran its code inside im.elf. Position-independent, no libc.
 *
 *   python -m tools.research.pack_mod_v2 --elf testmod.elf --name "A5K Test" \
 *       --on tm_on --off tm_off --bss 4 --auto-on --out A5KTest.mod
 */
#include <stdint.h>

extern volatile uint8_t __smod_bss[] __attribute__((visibility("hidden")));

static int sc3(int n, int a, int b, int c) {
    register int r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c;
    register int r7 __asm__("r7") = n;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

__attribute__((used)) void tm_on(int reason) {
    volatile uint32_t *calls = (volatile uint32_t *)__smod_bss;
    *calls += 1u;
    static const char path[] = "/android/mnt/sdcard/MODS/LOADER.LOG";
    static const char msg[] = "testmod-on-in-im.elf\n";
    int fd = sc3(5, (int)path, 0x441 /* O_WRONLY|O_CREAT|O_APPEND */, 0644);
    if (fd < 0) return;
    sc3(4, fd, (int)msg, sizeof(msg) - 1);
    sc3(6, fd, 0, 0);
    (void)reason;
}

__attribute__((used)) void tm_off(int reason) {
    static const char path[] = "/android/mnt/sdcard/MODS/LOADER.LOG";
    static const char msg[] = "testmod-off\n";
    int fd = sc3(5, (int)path, 0x441, 0644);
    if (fd < 0) return;
    sc3(4, fd, (int)msg, sizeof(msg) - 1);
    sc3(6, fd, 0, 0);
    (void)reason;
}
