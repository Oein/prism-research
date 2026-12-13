package dev.oein.minj;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Process;
import android.util.Log;
import android.util.SparseBooleanArray;
import android.view.KeyEvent;
import android.widget.TextView;

import java.io.File;
import java.util.List;

/**
 * One screen: card / payload / root state and the last inject result.
 *
 * The field a5000 always warm-resumes from a factory snapshot, so a live RAM injection is
 * cleared by every full power-off and there is no on-device autostart. This app re-injects
 * the prism-research mod loader into the running im.elf with no computer:
 *  1. centre: the start wrapper is posted to bootin (native root). The app waits for the
 *     wrapper's first line in tmpfs (proof it runs as root): the start is ARMED.
 *  2. The user half-presses the shutter. The camera itself leaves the app for its shooting
 *     screen (the app does not take the shutter keys, see notifyAppInfo), broadcasts
 *     ExitCompleted, and ExitCompletedReceiver ends this process.
 *  3. The wrapper sees the process gone and injects the staged .so payloads into im.elf
 *     (jni/minj_start.sh) -- A5KUSBX.SO (the Mod Manager USB channel, + usbx.exec) and/or
 *     LOADER.SO (the mod loader) -- entirely from the SD card. It is idempotent: a .so already
 *     mapped (a power-save sleep keeps it) is not re-injected.
 * MENU while armed cancels; MENU when not armed closes the app. Nothing is injected without
 * the centre press, and nothing runs while the app is open.
 */
public class MainActivity extends Activity {
    static final String TAG = "minj";
    private static final int SCAN_ENTER = 232;   // control wheel centre (ISV_KEY_ENTER)
    private static final int SCAN_MENU = 514;    // MENU (ISV_KEY_MENU)
    private static final int CONFIRM_MS = 8000;  // wait for the wrapper's first line

    private enum Phase { IDLE, POSTED, ARMED }

    private final Handler handler = new Handler();
    private final SparseBooleanArray pressed = new SparseBooleanArray();
    private TextView text;
    private volatile MinjState state;
    private String message = "";
    private Phase phase = Phase.IDLE;
    private long nonce;
    private long sentAt;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        text = new TextView(this);
        text.setTypeface(Typeface.MONOSPACE);
        text.setTextSize(13);
        text.setTextColor(Color.WHITE);
        text.setBackgroundColor(Color.BLACK);
        text.setPadding(16, 12, 16, 12);
        text.setText("ModInject\n\nreading the card ...");
        setContentView(text);
    }

    @Override
    protected void onResume() {
        super.onResume();
        notifyAppInfo();
        normalAutoPowerOff();
        refresh();
        if (phase == Phase.ARMED) handler.postDelayed(armedPoll, 1000);
    }

    @Override
    protected void onPause() {
        super.onPause();
        pressed.clear();
        handler.removeCallbacksAndMessages(null);
        if (phase == Phase.POSTED) phase = Phase.IDLE;   // not confirmed: keys work again on return
    }

    // ---- state ----

    private void refresh() {
        new Thread(new Runnable() {
            public void run() {
                final MinjState s = MinjState.read(getApplicationInfo().nativeLibraryDir);
                runOnUiThread(new Runnable() {
                    public void run() {
                        state = s;
                        render();
                    }
                });
            }
        }, "minj-state").start();
    }

    private void render() {
        MinjState s = state;
        StringBuilder b = new StringBuilder();
        b.append("ModInject -- prism-research mod loader\n\n");
        if (s == null) {
            b.append("reading the card ...\n");
            text.setText(b.toString());
            return;
        }
        b.append("Card     : ").append(s.cardDetail).append('\n');
        b.append("Payload  : ").append(s.payloadDetail).append('\n');
        b.append("Root     : ").append(s.rootProblem == null ? "available (bootin)" : "NOT available: " + s.rootProblem).append('\n');
        if (s.lastResult != null || s.lastExit >= 0) {
            b.append("Last run : ").append(s.lastWhen).append('\n');
            if (s.lastResult != null) b.append("  ").append(s.lastResult).append('\n');
            if (s.lastExit >= 0) b.append("  exit ").append(s.lastExit).append(": ").append(MinjState.exitText(s.lastExit)).append('\n');
        }
        if (s.note != null && phase == Phase.IDLE) b.append("Note     : ").append(s.note).append('\n');
        b.append('\n');
        if (message.length() > 0) b.append(message).append("\n\n");
        switch (phase) {
            case POSTED:
                break;
            case ARMED:
                b.append("[shutter half-press] go to the shooting screen and inject\n");
                b.append("[MENU]   cancel (nothing is injected)\n");
                break;
            default:
                String offer = s.startOffer();
                if (offer != null) {
                    b.append("[centre] ").append(offer).append('\n');
                } else if (!s.cardPresent) {
                    b.append("No card: nothing to inject. The camera stays stock.\n");
                } else if (!s.payloadOk) {
                    b.append("The card MODS payload is not usable: nothing will be injected.\n");
                } else if (s.rootProblem != null) {
                    b.append("No root path: nothing can be injected from this app.\n");
                }
                b.append("[MENU]   close\n");
        }
        text.setText(b.toString());
    }

    // ---- start ----

    private void arm() {
        MinjState s = state;
        if (phase != Phase.IDLE || s == null || s.startOffer() == null) return;
        int pid = Process.myPid();
        nonce = System.currentTimeMillis();
        String cmd;
        try {
            cmd = RootExec.injectCommand(getApplicationInfo().nativeLibraryDir, pid, nonce);
        } catch (IllegalStateException e) {
            message = "internal error: " + e.getMessage();
            render();
            return;
        }
        Log.i(TAG, "arm: " + cmd);
        int rc = RootExec.exec(cmd);
        if (rc != 0) {
            message = "The root command was NOT accepted (code " + rc + "). Nothing was injected; the camera is unchanged.";
            render();
            return;
        }
        phase = Phase.POSTED;
        sentAt = System.currentTimeMillis();
        message = "Command posted to bootin; waiting for it to answer ...";
        render();
        handler.postDelayed(confirm, 250);
    }

    private boolean outHas(String line, boolean prefix) {
        List<String> out = MinjState.readLines(new File(MinjState.RUN, "minj.out"), 50);
        if (out == null) return false;
        if (!out.isEmpty() && !out.get(0).equals("minj " + nonce)) return false;   // another run
        for (String l : out) if (prefix ? l.startsWith(line) : l.equals(line)) return true;
        return false;
    }

    private final Runnable confirm = new Runnable() {
        public void run() {
            if (outHas("minj " + nonce, false)) {
                Log.i(TAG, "arm: confirmed after " + (System.currentTimeMillis() - sentAt) + " ms");
                phase = Phase.ARMED;
                message = "ARMED (the inject command runs as root and waits for this app to close).\n"
                        + "Half-press the shutter: the camera goes to the shooting screen and the\n"
                        + "loader is injected there. Open this app again to see the result.";
                render();
                handler.postDelayed(armedPoll, 1000);
            } else if (System.currentTimeMillis() - sentAt > CONFIRM_MS) {
                Log.i(TAG, "arm: no answer after " + CONFIRM_MS + " ms");
                phase = Phase.IDLE;
                message = "No answer from the root command after " + (CONFIRM_MS / 1000) + " s: nothing has started.\n"
                        + "(If it runs late it waits for this app to close; MENU then still cancels it.)";
                render();
            } else {
                handler.postDelayed(this, 250);
            }
        }
    };

    /** While armed: the wrapper gives up by itself if the app stays open too long. */
    private final Runnable armedPoll = new Runnable() {
        public void run() {
            if (phase != Phase.ARMED) return;
            if (outHas("minj: app still open", true)) {
                phase = Phase.IDLE;
                message = "The start timed out (the shutter was not half-pressed): nothing was injected.";
                refresh();
                return;
            }
            handler.postDelayed(this, 1000);
        }
    };

    private void cancelAndClose() {
        int rc = RootExec.exec(RootExec.cancelCommand());
        Log.i(TAG, "cancel: rc " + rc);
        phase = Phase.IDLE;
        exitApp();
    }

    // ---- keys ----

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        int scan = event.getScanCode();
        if (event.getRepeatCount() == 0) Log.i(TAG, "key down scan=" + scan + " code=" + keyCode);
        pressed.put(scan, true);
        return true;    // every key that reaches the app is handled here
    }

    @Override
    public boolean onKeyUp(int keyCode, KeyEvent event) {
        int scan = event.getScanCode();
        if (!pressed.get(scan)) return true;     // released key pressed before we came to the front
        pressed.delete(scan);
        if (scan == SCAN_MENU || keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_MENU
                || keyCode == KeyEvent.KEYCODE_DEL) {
            if (phase == Phase.ARMED) cancelAndClose();
            else if (phase == Phase.IDLE) exitApp();
            return true;
        }
        if (scan == SCAN_ENTER || keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
            arm();
            return true;
        }
        return true;
    }

    /**
     * Tell the camera's app manager which activity is in front and which keys it takes,
     * exactly as the camera's own app list does. With this "pkey" list the camera keeps the
     * keys outside it: a shutter half-press makes the camera itself leave the app for its
     * shooting screen (DAConnectionManagerService state 4 -> finishComp -> ExitCompleted).
     * Wheel/centre and MENU still reach the app. Without a "pkey" list the camera hands every
     * key to the app, the shutter included (measured, boot/0023 s3).
     */
    private void notifyAppInfo() {
        Intent i = new Intent("com.android.server.DAConnectionManagerService.AppInfoReceive");
        i.putExtra("package_name", getComponentName().getPackageName());
        i.putExtra("class_name", getComponentName().getClassName());
        i.putExtra("pkey", new String[] {
            "KEY_LANC", "KEY_EVF", "KEY_MENU", "KEY_AFMF", "KEY_FN", "KEY_SK1", "KEY_SK2"});
        sendBroadcast(i);
    }

    /**
     * Put the camera's auto power-off back to normal. The Application List sets "APO/SPECIAL",
     * and that setting outlives the app: without this broadcast the camera never powered off by
     * itself after the app had closed (measured, boot/0023 s4).
     */
    private void normalAutoPowerOff() {
        Intent i = new Intent("com.android.server.DAConnectionManagerService.apo");
        i.putExtra("apo_info", "APO/NORMAL");
        sendBroadcast(i);
    }

    /**
     * Close the app. The camera's own framework class android.app.DAConnectionManager (not
     * in the SDK) has finish(), the call the camera's app list uses to hand the screen back
     * to the camera; the camera then shows the menu the app was opened from and broadcasts
     * ExitCompleted, and ExitCompletedReceiver ends this process. Without that class (not a
     * Sony camera) the app only goes back to the home activity.
     */
    private void exitApp() {
        try {
            Class<?> c = Class.forName("android.app.DAConnectionManager");
            Object dam = c.getConstructor(Context.class).newInstance(this);
            c.getMethod("finish").invoke(dam);
            Log.i(TAG, "exit: DAConnectionManager.finish()");
            return;
        } catch (Throwable t) {
            Log.i(TAG, "exit: DAConnectionManager not usable (" + t + "), going home");
        }
        finish();
        startActivity(new Intent(Intent.ACTION_MAIN)
                .addCategory(Intent.CATEGORY_HOME)
                .setFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
    }
}
