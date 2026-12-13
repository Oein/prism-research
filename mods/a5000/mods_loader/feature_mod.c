/* SMOD v2 feature mod for the a5000 mods_loader: demonstrates the feature-mod API the loader passes to
 * on()/off(). Instead of byte-patching a live firmware function, a feature mod asks the loader to change
 * how a *stock* menu item answers while the mod is applied, through the vtable interception the menu
 * already installs (getValue / isGray / isInvalid). The loader drops the overrides when the row is
 * switched Off. This mod has no firmware addresses and no hooks, so it is body-agnostic.
 *
 * This mod enables the Wireless tab's "View on TV" item, which the firmware grays out when no suitable
 * connection is present (selecting it otherwise pops up "this function is currently unavailable").
 * ProcId 0xAF is the item's ProcID, taken from cmnViewSettingPropertyListViewOnTvRoot in CautionConfig
 * (the id-0xD triple of its property list; its id-0x0 label resid is the string "TV에서 보기"). While
 * the mod is On, the loader's isGray/isInvalid interception reports 0xAF as not grayed and not invalid,
 * so the row turns selectable; switching the row Off drops the override and the firmware grays it again.
 *
 *   python -m tools.research.pack_mod_v2 --elf feature_mod.elf --name "A5K Feature" \
 *       --on fm_on --off fm_off --out A5KFeature.mod
 */
#define VIEW_ON_TV_PROCID 0xAF
#include <stdint.h>

/* Must match MlApi in loader.c. */
typedef struct { int (*force_value)(int id, int val); int (*force_ungray)(int id); } MlApi;

static int sc3(int n, int a, int b, int c) {
    register int r0 __asm__("r0") = a, r1 __asm__("r1") = b, r2 __asm__("r2") = c;
    register int r7 __asm__("r7") = n;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

static void logline(const char *msg, int len) {
    static const char path[] = "/android/mnt/sdcard/MODS/LOADER.LOG";
    int fd = sc3(5, (int)path, 0x441 /* O_WRONLY|O_CREAT|O_APPEND */, 0644);
    if (fd < 0) return;
    sc3(4, fd, (int)msg, len);
    sc3(6, fd, 0, 0);
}

__attribute__((used)) void fm_on(int reason, const MlApi *api) {
    (void)reason;
    if (api && api->force_ungray && api->force_ungray(VIEW_ON_TV_PROCID) == 0) {
        static const char ok[] = "feature-on-viewontv-ungray\n";
        logline(ok, sizeof(ok) - 1);
    } else {
        static const char bad[] = "feature-on-api-bad\n";
        logline(bad, sizeof(bad) - 1);
    }
}

__attribute__((used)) void fm_off(int reason, const MlApi *api) {
    (void)reason; (void)api;   /* the loader clears this row's overrides automatically */
    static const char msg[] = "feature-off\n";
    logline(msg, sizeof(msg) - 1);
}
