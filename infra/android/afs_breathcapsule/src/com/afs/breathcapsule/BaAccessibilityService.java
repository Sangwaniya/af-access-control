package com.afs.breathcapsule;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Watches stock BR (com.justec.launcher) result screens for both Passive and Auto/Active tests,
 * immediately forwards live BAC readings to FloatingBaOverlayService, and fills armed user Name/ID
 * into BR's editable result fields when present.
 */
public final class BaAccessibilityService extends AccessibilityService {
    private static final String BR_PACKAGE = "com.justec.launcher";
    private static final String ACTIVE_SESSION_PATH = "/sdcard/user/afs_active_session.json";
    private static final Pattern NUMBER_PATTERN = Pattern.compile("(-?\\d+(?:\\.\\d+)?)");

    private final Handler handler = new Handler(Looper.getMainLooper());
    private String currentWindowClass = "";
    private boolean captureSentForCurrentResult = false;
    private String lastCapturedScreenSig = "";
    private long lastCapturedAtMs = 0L;
    private boolean fieldsFilledForCurrentScreen = false;

    private String recentFillName = null;
    private String recentFillPassCode = null;
    private long recentFillExpiresAtMs = 0L;

    private Runnable pendingEmitRunnable = null;
    private String pendingScreenSig = null;

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        AccessibilityServiceInfo info = new AccessibilityServiceInfo();
        info.eventTypes = AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                | AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED;
        info.feedbackType = AccessibilityServiceInfo.FEEDBACK_GENERIC;
        info.flags = AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS
                | AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
                | AccessibilityServiceInfo.FLAG_INCLUDE_NOT_IMPORTANT_VIEWS;
        info.notificationTimeout = 120;
        info.packageNames = new String[]{BR_PACKAGE};
        setServiceInfo(info);
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || event.getPackageName() == null) {
            return;
        }
        if (!BR_PACKAGE.equals(event.getPackageName().toString())) {
            return;
        }
        if (event.getEventType() == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                && event.getClassName() != null) {
            String cls = event.getClassName().toString();
            if (cls.contains("Activity") || cls.contains("Launcher")) {
                if (!cls.equals(currentWindowClass)) {
                    currentWindowClass = cls;
                    resetScreenCycle();
                }
            }
        }

        String lowerCls = currentWindowClass.toLowerCase(Locale.ROOT);
        if (lowerCls.contains("history")
                || lowerCls.contains("setting")
                || lowerCls.contains("calibrate")
                || lowerCls.contains("maintain")
                || lowerCls.contains("login")
                || lowerCls.endsWith(".mainactivity")
                || "mainactivity".equals(lowerCls)) {
            resetScreenCycle();
            return;
        }

        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) {
            return;
        }
        try {
            Map<String, AccessibilityNodeInfo> byId = new HashMap<>();
            collectNodes(root, byId, 0);

            if (byId.containsKey("et_history_search")) {
                resetScreenCycle();
                return;
            }

            tryPopulateArmedUserFields(byId);

            if (byId.containsKey("bt_stop_test") || byId.containsKey("tv_blow_running")) {
                cancelPendingEmit();
                captureSentForCurrentResult = false;
                return;
            }

            ParsedResult parsed = extractResultFromScreen(byId, lowerCls);
            if (parsed == null) {
                if (!byId.containsKey("ll_value_show")
                        && !byId.containsKey("result_value")
                        && !byId.containsKey("ll_active_result_root")) {
                    captureSentForCurrentResult = false;
                }
                return;
            }

            final String screenSig = parsed.mode + "|" + parsed.seq + "|" + parsed.rawValue + "|" + parsed.unit;
            long now = System.currentTimeMillis();
            if (captureSentForCurrentResult && screenSig.equals(lastCapturedScreenSig)) {
                return;
            }
            if (screenSig.equals(pendingScreenSig)) {
                return;
            }
            cancelPendingEmit();
            pendingScreenSig = screenSig;
            final ParsedResult settled = parsed;
            pendingEmitRunnable = new Runnable() {
                @Override
                public void run() {
                    pendingEmitRunnable = null;
                    pendingScreenSig = null;
                    long ts = System.currentTimeMillis();
                    if (captureSentForCurrentResult && screenSig.equals(lastCapturedScreenSig)) {
                        return;
                    }
                    captureSentForCurrentResult = true;
                    lastCapturedScreenSig = screenSig;
                    lastCapturedAtMs = ts;
                    snapshotArmedForAutofill();
                    dispatchCapturedResult(settled, ts);
                }
            };
            handler.postDelayed(pendingEmitRunnable, 450L);
        } finally {
            root.recycle();
        }
    }

    @Override
    public void onInterrupt() {
        cancelPendingEmit();
    }

    @Override
    public void onDestroy() {
        cancelPendingEmit();
        super.onDestroy();
    }

    private void resetScreenCycle() {
        cancelPendingEmit();
        captureSentForCurrentResult = false;
        fieldsFilledForCurrentScreen = false;
    }

    private void cancelPendingEmit() {
        if (pendingEmitRunnable != null) {
            handler.removeCallbacks(pendingEmitRunnable);
            pendingEmitRunnable = null;
        }
        pendingScreenSig = null;
    }

    private void collectNodes(
            AccessibilityNodeInfo node,
            Map<String, AccessibilityNodeInfo> byId,
            int depth) {
        if (node == null || depth > 28) {
            return;
        }
        if (!node.isVisibleToUser()) {
            return;
        }
        String resId = node.getViewIdResourceName();
        if (resId != null) {
            int slash = resId.indexOf(":id/");
            String shortId = slash >= 0 ? resId.substring(slash + 4) : resId;
            if (!byId.containsKey(shortId)) {
                byId.put(shortId, node);
            }
        }
        int childCount = node.getChildCount();
        for (int i = 0; i < childCount; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                collectNodes(child, byId, depth + 1);
            }
        }
    }

    private void snapshotArmedForAutofill() {
        JSONObject sess = readActiveSessionFile();
        if (sess != null) {
            String name = sess.optString("employee_name", "").trim();
            String code = sess.optString("display_pass_code", sess.optString("employee_id", "")).trim();
            if (!name.isEmpty()) {
                recentFillName = name;
                recentFillPassCode = code;
                recentFillExpiresAtMs = System.currentTimeMillis() + 15000L;
            }
        }
    }

    private void tryPopulateArmedUserFields(Map<String, AccessibilityNodeInfo> byId) {
        if (fieldsFilledForCurrentScreen) {
            return;
        }
        AccessibilityNodeInfo nameNode = firstNode(byId, "et_testee", "et_input_testee");
        AccessibilityNodeInfo idNode = firstNode(
                byId, "et_driving_license", "et_testee_id", "et_input_driving_license"
        );
        if (nameNode == null && idNode == null) {
            return;
        }

        String fillName = null;
        String fillPass = null;
        JSONObject sess = readActiveSessionFile();
        if (sess != null) {
            fillName = sess.optString("employee_name", "").trim();
            fillPass = sess.optString("display_pass_code", sess.optString("employee_id", "")).trim();
        } else if (recentFillName != null && System.currentTimeMillis() <= recentFillExpiresAtMs) {
            fillName = recentFillName;
            fillPass = recentFillPassCode != null ? recentFillPassCode : "";
        }
        if (fillName == null || fillName.isEmpty()) {
            return;
        }

        boolean didAny = false;
        if (nameNode != null && isEditableAndBlank(nameNode)) {
            Bundle args = new Bundle();
            args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, fillName);
            didAny |= nameNode.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
        }
        if (idNode != null && fillPass != null && !fillPass.isEmpty() && isEditableAndBlank(idNode)) {
            Bundle args = new Bundle();
            args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, fillPass);
            didAny |= idNode.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
        }
        if (didAny) {
            fieldsFilledForCurrentScreen = true;
        }
    }

    private static boolean isEditableAndBlank(AccessibilityNodeInfo node) {
        if (!node.isEditable()) {
            return false;
        }
        CharSequence txt = node.getText();
        return txt == null || txt.toString().trim().isEmpty();
    }

    private static AccessibilityNodeInfo firstNode(Map<String, AccessibilityNodeInfo> byId, String... keys) {
        for (String key : keys) {
            AccessibilityNodeInfo n = byId.get(key);
            if (n != null) {
                return n;
            }
        }
        return null;
    }

    private static String nodeText(AccessibilityNodeInfo node) {
        if (node == null || node.getText() == null) {
            return "";
        }
        return node.getText().toString().trim();
    }

    private ParsedResult extractResultFromScreen(Map<String, AccessibilityNodeInfo> byId, String lowerCls) {
        // Case 1: Active Result screen or Investigate Result screen
        AccessibilityNodeInfo resValNode = firstNode(
                byId, "result_value", "result_value_2", "tv_test_value_show", "tv_test_value"
        );
        if (resValNode != null
                && (lowerCls.contains("result")
                || lowerCls.contains("active")
                || byId.containsKey("ll_active_result_root")
                || byId.containsKey("rl_active_res_content")
                || byId.containsKey("et_testee")
                || byId.containsKey("tv_sequence_number"))) {
            String rawVal = nodeText(resValNode);
            AccessibilityNodeInfo unitNode = firstNode(byId, "tv_result_unit", "tv_unit");
            String unit = nodeText(unitNode);
            String seq = nodeText(byId.get("tv_sequence_number"));
            Double bac = parseBacValue(rawVal, unit);
            if (bac != null) {
                String mode = (lowerCls.contains("investigate") && !byId.containsKey("ll_active_result_root"))
                        ? "Passive"
                        : "Auto";
                return new ParsedResult(bac, rawVal, unit, mode, seq);
            }
        }

        // Case 2: Passive Quick/Investigate Screen (InvestigateMainActivity / InvestigateActivity)
        // Only read after test finishes (bt_stop_test is hidden; setStartViewStatu shows "0" while bt_stop_test is visible).
        AccessibilityNodeInfo passiveValNode = byId.get("tv_value_show");
        if (passiveValNode != null && !byId.containsKey("bt_stop_test")) {
            boolean panelVisible = byId.containsKey("ll_value_show")
                    || lowerCls.contains("investigate")
                    || byId.containsKey("tv_unit");
            if (panelVisible) {
                String rawVal = nodeText(passiveValNode);
                String unit = nodeText(byId.get("tv_unit"));
                Double bac = parseBacValue(rawVal, unit);
                if (bac != null) {
                    return new ParsedResult(bac, rawVal, unit, "Passive", "");
                }
            }
        }
        return null;
    }

    private static Double parseBacValue(String rawValue, String unit) {
        if (rawValue == null) {
            return null;
        }
        String cleaned = rawValue.trim();
        if (cleaned.isEmpty() || "--".equals(cleaned) || "...".equals(cleaned)) {
            return null;
        }
        String lower = cleaned.toLowerCase(Locale.ROOT);
        if (lower.contains("wait")
                || lower.contains("heat")
                || lower.contains("blow")
                || lower.contains("ready")
                || lower.contains("analy")
                || lower.contains("fail")
                || lower.contains("error")
                || lower.contains("retry")
                || lower.contains("insufficient")
                || lower.contains("interrupt")
                || lower.contains("abort")
                || lower.contains("timeout")
                || lower.contains("cancel")
                || cleaned.contains("\u5931\u8d25")
                || cleaned.contains("\u8d85\u65f6")
                || cleaned.contains("\u4e2d\u65ad")) {
            return null;
        }
        if (lower.contains("no alcohol")
                || "zero".equals(lower)
                || "pass".equals(lower)
                || "normal".equals(lower)
                || cleaned.contains("\u65e0\u9152\u7cbe")) {
            return 0.0;
        }

        Matcher m = NUMBER_PATTERN.matcher(cleaned);
        if (m.find()) {
            try {
                double val = Double.parseDouble(m.group(1));
                if (val < 0 || val > 2000) {
                    return null;
                }
                String u = unit == null ? "" : unit.toLowerCase(Locale.ROOT);
                if (u.contains("ug/l")) {
                    val = val / 10.0;
                } else if (u.contains("mg/l") && !u.contains("100ml")) {
                    val = val * 200.0;
                }
                return Math.round(val * 1000.0) / 1000.0;
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        if (lower.contains("have alcohol")
                || lower.contains("alcohol detected")
                || lower.contains("positive")
                || lower.contains("over")
                || cleaned.contains("\u6709\u9152\u7cbe")
                || cleaned.contains("\u9189\u9152")) {
            return 50.0;
        }
        return null;
    }

    private void dispatchCapturedResult(ParsedResult res, long capturedMs) {
        Log.i(
                "BaAccessibilitySvc",
                "Captured " + res.mode + " value=" + res.bacMgPer100Ml + " unit=" + res.unit
        );
        Intent svc = new Intent(this, FloatingBaOverlayService.class);
        svc.setAction(FloatingBaOverlayService.ACTION_LIVE_TEST_CAPTURED);
        svc.putExtra("bac_mg_per_100ml", res.bacMgPer100Ml);
        svc.putExtra("test_mode", res.mode);
        svc.putExtra("unit", res.unit);
        svc.putExtra("sequence_no", res.seq);
        svc.putExtra("captured_ms", capturedMs);
        RosterBroadcastReceiver.startServiceCompat(this, svc);
    }

    private static JSONObject readActiveSessionFile() {
        try {
            File file = new File(ACTIVE_SESSION_PATH);
            if (!file.isFile()) {
                return null;
            }
            FileInputStream fis = new FileInputStream(file);
            byte[] data = new byte[(int) file.length()];
            int read = 0;
            while (read < data.length) {
                int chunk = fis.read(data, read, data.length - read);
                if (chunk < 0) break;
                read += chunk;
            }
            fis.close();
            return new JSONObject(new String(data, 0, read, StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            return null;
        }
    }

    private static final class ParsedResult {
        final double bacMgPer100Ml;
        final String rawValue;
        final String unit;
        final String mode;
        final String seq;

        ParsedResult(double bacMgPer100Ml, String rawValue, String unit, String mode, String seq) {
            this.bacMgPer100Ml = bacMgPer100Ml;
            this.rawValue = rawValue;
            this.unit = unit;
            this.mode = mode;
            this.seq = seq;
        }
    }
}
