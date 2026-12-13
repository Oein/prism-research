package dev.oein.minj;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

/**
 * Read-only snapshot of what the app needs to show. Everything here is read from the app's
 * own (chroot) view of the camera: the card at /mnt/sdcard, the inject tmpfs directory at
 * /a5k (native /android/a5k) and the card log. Nothing is written. Whether im.elf is
 * actually injected is decided by the root wrapper (which can read /proc/&lt;im.elf&gt;/maps);
 * the app only shows the payload and the last result the wrapper reported.
 */
final class MinjState {
    // App (chroot) view
    static final String CARD = "/mnt/sdcard";
    static final String MODS = CARD + "/MODS";
    static final String RUN = "/a5k";

    /** Card files the injector cannot run without (8.3 names on the FUSE card). */
    static final String[] REQUIRED = {"A5KINJ", "LOADER.SO"};
    static final long INJ_MIN = 100 * 1024;   // A5KINJ is a static ARM binary (~450 KB)
    static final long SO_MIN = 2 * 1024;       // LOADER.SO (~10 KB)

    boolean cardPresent;
    String cardDetail = "";
    boolean payloadOk;
    String payloadDetail = "";
    int modCount;
    String rootProblem;         // null = root exec available
    String lastResult;          // wrapper "result:" line
    int lastExit = -1;
    String lastWhen = "";       // "this boot" / "LOADER.LOG"
    String note;                // wrapper note (app still open, cancelled, ...)

    /** @param libDir the app's nativeLibraryDir (holds the start wrapper) */
    static MinjState read(String libDir) {
        MinjState s = new MinjState();
        s.readCard();
        s.rootProblem = RootExec.probe();
        if (s.rootProblem == null && !new File(libDir, RootExec.WRAPPER).isFile()) {
            s.rootProblem = "start wrapper " + libDir + "/" + RootExec.WRAPPER + " missing";
        }
        s.readRuntime();
        return s;
    }

    private void readCard() {
        File mods = new File(MODS);
        String[] top = new File(CARD).list();
        if (mods.isDirectory()) {
            cardPresent = true;
            cardDetail = "present, " + MODS + " found";
        } else if (top != null && top.length > 0) {
            cardPresent = true;
            cardDetail = "present, but no MODS folder";
            payloadDetail = "no MODS payload on this card";
            return;
        } else {
            cardPresent = false;
            cardDetail = "no card (or the card cannot be read)";
            payloadDetail = "-";
            return;
        }
        List<String> problems = new ArrayList<String>();
        for (String n : REQUIRED) {
            if (!new File(mods, n).isFile()) problems.add(n + " missing");
        }
        File inj = new File(mods, "A5KINJ");
        if (inj.isFile() && inj.length() < INJ_MIN) problems.add("A5KINJ too small");
        File so = new File(mods, "LOADER.SO");
        if (so.isFile() && so.length() < SO_MIN) problems.add("LOADER.SO too small");
        String[] names = mods.list();
        if (names != null) {
            for (String n : names) if (n.toUpperCase().endsWith(".MOD")) modCount++;
        }
        if (modCount == 0) problems.add("no .MOD on the card");
        boolean menu = new File(mods, "MENU").isFile();
        boolean apply = new File(mods, "APPLY").isFile();
        payloadOk = problems.isEmpty();
        if (payloadOk) {
            String mode = menu ? "MENU rows" : apply ? "auto-apply" : "discover-only (no MENU/APPLY marker)";
            payloadDetail = "OK (" + modCount + " mod" + (modCount == 1 ? "" : "s") + ", mode: " + mode + ")";
        } else {
            payloadDetail = "INVALID: " + join(problems);
        }
    }

    private void readRuntime() {
        // Our own run in this boot: tmpfs minj.out ("minj <nonce>", wrapper output, "exit=N").
        List<String> out = readLines(new File(RUN, "minj.out"), 200);
        if (out != null) {
            for (String l : out) {
                if (l.startsWith("exit=")) lastExit = parseInt(l.substring(5));
                if (l.contains("result: ")) lastResult = l.substring(l.indexOf("result: ") + 8);
                if (l.startsWith("minj: ")) note = l.substring(6);
            }
            if (lastResult != null || lastExit >= 0) lastWhen = "this boot";
        }
        // Card log: the loader's own last lines, possibly from an earlier boot.
        if (lastResult == null && cardPresent) {
            List<String> log = readLines(new File(MODS, "LOADER.LOG"), 400);
            if (log != null && !log.isEmpty()) {
                lastResult = log.get(log.size() - 1);
                lastWhen = "LOADER.LOG on the card";
            }
        }
    }

    /** What pressing the centre key would do, or null if it must not be offered. */
    String startOffer() {
        if (!cardPresent || !payloadOk || rootProblem != null) return null;
        return "inject the mod loader into im.elf (from the card)";
    }

    static String exitText(int code) {
        switch (code) {
            case 0: return "injected (or already injected)";
            case 1: return "inject failed; the camera is unchanged (power cycle = stock)";
            default: return code < 0 ? "" : "unknown exit code";
        }
    }

    // ---- small helpers ----

    static List<String> readLines(File f, int max) {
        BufferedReader r = null;
        try {
            r = new BufferedReader(new FileReader(f), 8192);
            List<String> out = new ArrayList<String>();
            String l;
            while ((l = r.readLine()) != null) {
                out.add(l);
                if (out.size() > max) out.remove(0);
            }
            return out;
        } catch (IOException e) {
            return null;
        } finally {
            if (r != null) try { r.close(); } catch (IOException ignored) { }
        }
    }

    private static int parseInt(String s) {
        try {
            return Integer.parseInt(s.trim());
        } catch (NumberFormatException e) {
            return -1;
        }
    }

    private static String join(List<String> l) {
        StringBuilder b = new StringBuilder();
        for (String s : l) {
            if (b.length() > 0) b.append(", ");
            b.append(s);
        }
        return b.toString();
    }
}
