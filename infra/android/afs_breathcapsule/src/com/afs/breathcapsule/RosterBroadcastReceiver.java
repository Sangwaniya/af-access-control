package com.afs.breathcapsule;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public final class RosterBroadcastReceiver extends BroadcastReceiver {
    public static final String ACTION_INTERNAL_REFRESH = "com.afs.breathcapsule.INTERNAL_REFRESH";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null) {
            return;
        }
        Intent notify = new Intent(ACTION_INTERNAL_REFRESH);
        notify.setPackage(context.getPackageName());
        if (intent.hasExtra("gate_id")) {
            notify.putExtra("gate_id", intent.getStringExtra("gate_id"));
        }
        if (intent.hasExtra("workstation_code")) {
            notify.putExtra("workstation_code", intent.getStringExtra("workstation_code"));
        }
        context.sendBroadcast(notify);
    }
}
