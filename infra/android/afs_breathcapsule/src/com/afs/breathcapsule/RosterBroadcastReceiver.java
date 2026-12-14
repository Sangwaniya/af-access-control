package com.afs.breathcapsule;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.provider.Settings;

public final class RosterBroadcastReceiver extends BroadcastReceiver {
    public static final String ACTION_INTERNAL_REFRESH = "com.afs.breathcapsule.INTERNAL_REFRESH";
    public static final String ACTION_SESSION_CLEARED = "com.afs.breathcapsule.ACTION_SESSION_CLEARED";
    public static final String ACTION_RECORDS_UPDATED = "com.afs.breathcapsule.ACTION_RECORDS_UPDATED";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null) {
            return;
        }
        Intent notify = new Intent(ACTION_INTERNAL_REFRESH);
        notify.setPackage(context.getPackageName());
        copyExtras(intent, notify);
        if (ACTION_SESSION_CLEARED.equals(intent.getAction())) {
            notify.putExtra("armed_active", false);
        } else if (ACTION_RECORDS_UPDATED.equals(intent.getAction())) {
            notify.putExtra("records_updated", true);
        }
        context.sendBroadcast(notify);

        if (Settings.canDrawOverlays(context)) {
            Intent svc = new Intent(context, FloatingBaOverlayService.class);
            svc.setAction(FloatingBaOverlayService.ACTION_SYNC_FROM_BROADCAST);
            copyExtras(intent, svc);
            if (ACTION_SESSION_CLEARED.equals(intent.getAction())) {
                svc.putExtra("armed_active", false);
            } else if (ACTION_RECORDS_UPDATED.equals(intent.getAction())) {
                svc.putExtra("records_updated", true);
            }
            startServiceCompat(context, svc);
        }
    }

    private static void copyExtras(Intent src, Intent dst) {
        if (src.hasExtra("gate_id")) {
            dst.putExtra("gate_id", src.getStringExtra("gate_id"));
        }
        if (src.hasExtra("workstation_code")) {
            dst.putExtra("workstation_code", src.getStringExtra("workstation_code"));
        }
        if (src.hasExtra("roster_count")) {
            dst.putExtra("roster_count", src.getIntExtra("roster_count", 0));
        }
        if (src.hasExtra("auto_expand")) {
            dst.putExtra("auto_expand", src.getBooleanExtra("auto_expand", false));
        }
        if (src.hasExtra("armed_active")) {
            dst.putExtra("armed_active", src.getBooleanExtra("armed_active", false));
        }
        if (src.hasExtra("armed_employee_name")) {
            dst.putExtra("armed_employee_name", src.getStringExtra("armed_employee_name"));
        }
        if (src.hasExtra("armed_pass_code")) {
            dst.putExtra("armed_pass_code", src.getStringExtra("armed_pass_code"));
        }
        if (src.hasExtra("event_note")) {
            dst.putExtra("event_note", src.getStringExtra("event_note"));
        }
        if (src.hasExtra("punch_direction")) {
            dst.putExtra("punch_direction", src.getStringExtra("punch_direction"));
        }
        if (src.hasExtra("disconnect_grace_sec")) {
            dst.putExtra("disconnect_grace_sec", src.getIntExtra("disconnect_grace_sec", 60));
        }
    }

    public static void startServiceCompat(Context context, Intent svc) {
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                Context.class.getMethod("startForegroundService", Intent.class).invoke(context, svc);
                return;
            }
        } catch (Exception ignored) {
            // Fall through to startService
        }
        try {
            context.startService(svc);
        } catch (Exception ignored) {
            // Non-fatal
        }
    }
}
