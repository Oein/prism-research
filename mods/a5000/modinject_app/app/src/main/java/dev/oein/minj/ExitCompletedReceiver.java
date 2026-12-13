package dev.oein.minj;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * The camera broadcasts ExitCompleted once it has finished leaving an app and is back on
 * its own screen. The inject command waits for this process to be gone before it runs
 * (RootExec.injectCommand), so the process ends here instead of staying cached.
 */
public class ExitCompletedReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        android.util.Log.i(MainActivity.TAG, "ExitCompleted -> process ends");
        android.os.Process.killProcess(android.os.Process.myPid());
    }
}
