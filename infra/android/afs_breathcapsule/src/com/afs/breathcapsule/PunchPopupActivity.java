package com.afs.breathcapsule;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class PunchPopupActivity extends Activity {
    private static final String EDGE_BASE_URL = "http://127.0.0.1:8000";
    private static final String ROSTER_FILE_PATH = "/sdcard/user/afs_roster.json";
    private static final String ACTIVE_SESSION_PATH = "/sdcard/user/afs_active_session.json";
    private static final int PAGE_SIZE = 10;
    private static final int REQ_OVERLAY_PERMISSION = 4301;

    private static final class PunchUser {
        final String employeeId;
        final String employeeName;
        final String passCode;
        final String identityId;
        final String gateId;
        final String timeShort;
        final String decision;
        final String resultingPresence;
        final String deviceName;
        final String uniqueKey;

        PunchUser(
                String employeeId,
                String employeeName,
                String passCode,
                String identityId,
                String gateId,
                String timeShort,
                String decision,
                String resultingPresence,
                String deviceName) {
            this.employeeId = employeeId;
            this.employeeName = employeeName;
            this.passCode = passCode;
            this.identityId = identityId;
            this.gateId = gateId;
            this.timeShort = timeShort;
            this.decision = decision;
            this.resultingPresence = resultingPresence;
            this.deviceName = deviceName;
            this.uniqueKey = !identityId.isEmpty() ? identityId : (!passCode.isEmpty() ? passCode : employeeId);
        }

        String directionTag() {
            if ("ACCEPTED_OUT".equals(decision)
                    || ("DUPLICATE_IGNORED".equals(decision) && "OUTSIDE".equals(resultingPresence))) {
                return "OUT";
            }
            return "IN";
        }
    }

    private final List<PunchUser> users = new ArrayList<>();
    private final Set<String> seenKeys = new HashSet<>();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    private TextView headerTitle;
    private TextView headerSubtitle;
    private TextView statusBanner;
    private Button overlayPermBtn;
    private ListView listView;
    private Button fetchMoreBtn;
    private Button refreshBtn;
    private Button closeBtn;
    private PunchAdapter adapter;

    private String gateId = "G2_MAIN";
    private String workstationCode = "WKS-GATE";
    private boolean hasMore = false;
    private int totalCount = 0;
    private boolean isLoading = false;
    private boolean receiverRegistered = false;

    private final BroadcastReceiver refreshReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            applyIntentMetadata(intent);
            loadPage(0, false);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                        | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        );

        applyIntentMetadata(getIntent());
        if (tryStartFloatingOverlayAndExit(getIntent())) {
            return;
        }

        setContentView(buildContentView());

        if (!receiverRegistered) {
            registerReceiver(
                    refreshReceiver,
                    new IntentFilter(RosterBroadcastReceiver.ACTION_INTERNAL_REFRESH)
            );
            receiverRegistered = true;
        }
        loadPage(0, false);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        applyIntentMetadata(intent);
        if (tryStartFloatingOverlayAndExit(intent)) {
            return;
        }
        loadPage(0, false);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_OVERLAY_PERMISSION && Settings.canDrawOverlays(this)) {
            tryStartFloatingOverlayAndExit(getIntent());
        }
    }

    @Override
    protected void onDestroy() {
        if (receiverRegistered) {
            unregisterReceiver(refreshReceiver);
            receiverRegistered = false;
        }
        executor.shutdownNow();
        super.onDestroy();
    }

    private boolean tryStartFloatingOverlayAndExit(Intent intent) {
        if (!Settings.canDrawOverlays(this)) {
            return false;
        }
        if (intent != null && intent.getBooleanExtra("fallback_activity", false)) {
            return false;
        }
        Intent svc = new Intent(this, FloatingBaOverlayService.class);
        svc.setAction(FloatingBaOverlayService.ACTION_EXPAND_POPUP);
        svc.putExtra("gate_id", gateId);
        svc.putExtra("workstation_code", workstationCode);
        svc.putExtra("auto_expand", true);
        RosterBroadcastReceiver.startServiceCompat(this, svc);
        launchVendorBaAndFinish();
        return true;
    }

    private void applyIntentMetadata(Intent intent) {
        if (intent == null) {
            return;
        }
        String extraGate = intent.getStringExtra("gate_id");
        if (extraGate != null && !extraGate.trim().isEmpty()) {
            gateId = extraGate.trim().toUpperCase();
        }
        String extraWks = intent.getStringExtra("workstation_code");
        if (extraWks != null && !extraWks.trim().isEmpty()) {
            workstationCode = extraWks.trim().toUpperCase();
        }
    }

    private int dp(int value) {
        return Math.round(
                TypedValue.applyDimension(
                        TypedValue.COMPLEX_UNIT_DIP,
                        value,
                        getResources().getDisplayMetrics()
                )
        );
    }

    private View buildContentView() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.WHITE);
        root.setPadding(dp(12), dp(12), dp(12), dp(12));

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable headerBg = new GradientDrawable();
        headerBg.setColor(Color.parseColor("#0F2744"));
        headerBg.setCornerRadius(dp(8));
        header.setBackground(headerBg);
        header.setPadding(dp(12), dp(10), dp(12), dp(10));

        headerTitle = new TextView(this);
        headerTitle.setTextColor(Color.WHITE);
        headerTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        headerTitle.setTypeface(Typeface.DEFAULT_BOLD);
        headerTitle.setText("BA Gate Punch-In Users");
        header.addView(headerTitle);

        headerSubtitle = new TextView(this);
        headerSubtitle.setTextColor(Color.parseColor("#CBD5E1"));
        headerSubtitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        headerSubtitle.setPadding(0, dp(2), 0, 0);
        headerSubtitle.setText("Gate: " + gateId + " · Recent 10");
        header.addView(headerSubtitle);
        root.addView(header);

        overlayPermBtn = makeButton("Enable Floating Pop-up Inside BR", "#D97706", Color.WHITE);
        overlayPermBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                Intent permIntent = new Intent(
                        Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:" + getPackageName())
                );
                startActivityForResult(permIntent, REQ_OVERLAY_PERMISSION);
            }
        });
        LinearLayout.LayoutParams permLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        permLp.topMargin = dp(8);
        overlayPermBtn.setVisibility(Settings.canDrawOverlays(this) ? View.GONE : View.VISIBLE);
        root.addView(overlayPermBtn, permLp);

        statusBanner = new TextView(this);
        statusBanner.setTextColor(Color.parseColor("#1E293B"));
        statusBanner.setBackgroundColor(Color.parseColor("#F1F5F9"));
        statusBanner.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        statusBanner.setPadding(dp(10), dp(6), dp(10), dp(6));
        statusBanner.setText("Syncing gate punches...");
        LinearLayout.LayoutParams statusLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        statusLp.topMargin = dp(8);
        root.addView(statusBanner, statusLp);

        listView = new ListView(this);
        listView.setDividerHeight(dp(1));
        adapter = new PunchAdapter();
        listView.setAdapter(adapter);
        listView.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int position, long id) {
                if (position >= 0 && position < users.size() && !isLoading) {
                    armUserAndProceed(users.get(position));
                }
            }
        });
        LinearLayout.LayoutParams listLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(270)
        );
        listLp.topMargin = dp(8);
        root.addView(listView, listLp);

        LinearLayout footer = new LinearLayout(this);
        footer.setOrientation(LinearLayout.HORIZONTAL);
        footer.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams footerLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        footerLp.topMargin = dp(10);

        fetchMoreBtn = makeButton("Fetch More (+10)", "#1D4ED8", Color.WHITE);
        fetchMoreBtn.setVisibility(View.GONE);
        fetchMoreBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                loadPage(users.size(), true);
            }
        });
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.4f);
        btnLp.rightMargin = dp(6);
        footer.addView(fetchMoreBtn, btnLp);

        refreshBtn = makeButton("Refresh", "#E2E8F0", Color.parseColor("#0F172A"));
        refreshBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                loadPage(0, false);
            }
        });
        LinearLayout.LayoutParams refLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f);
        refLp.rightMargin = dp(6);
        footer.addView(refreshBtn, refLp);

        closeBtn = makeButton("Close", "#334155", Color.WHITE);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                launchVendorBaAndFinish();
            }
        });
        LinearLayout.LayoutParams closeLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 0.9f);
        footer.addView(closeBtn, closeLp);

        root.addView(footer, footerLp);
        return root;
    }

    private Button makeButton(String text, String bgHex, int textColor) {
        Button btn = new Button(this);
        btn.setText(text);
        btn.setAllCaps(false);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        btn.setTextColor(textColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.parseColor(bgHex));
        bg.setCornerRadius(dp(6));
        btn.setBackground(bg);
        btn.setPadding(dp(8), dp(8), dp(8), dp(8));
        return btn;
    }

    private void loadPage(final int offset, final boolean append) {
        if (isLoading) {
            return;
        }
        isLoading = true;
        fetchMoreBtn.setEnabled(false);
        refreshBtn.setEnabled(false);
        statusBanner.setText(append ? "Fetching more gate users..." : "Loading recent 10 at " + gateId + "...");

        executor.execute(new Runnable() {
            @Override
            public void run() {
                JSONObject payload = fetchFromUsbBridge(offset);
                boolean fromCache = false;
                if (payload == null && !append) {
                    payload = readLocalRosterFile();
                    fromCache = true;
                }
                final JSONObject finalPayload = payload;
                final boolean finalFromCache = fromCache;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        refreshBtn.setEnabled(true);
                        applyRosterPayload(finalPayload, append, finalFromCache);
                    }
                });
            }
        });
    }

    private JSONObject fetchFromUsbBridge(int offset) {
        HttpURLConnection conn = null;
        try {
            String query = EDGE_BASE_URL
                    + "/api/essl/recent_punches?limit=" + PAGE_SIZE
                    + "&offset=" + offset
                    + "&refresh=true";
            conn = (HttpURLConnection) new URL(query).openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(2500);
            conn.setReadTimeout(3500);
            int code = conn.getResponseCode();
            if (code != 200) {
                return null;
            }
            BufferedReader reader = new BufferedReader(
                    new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8)
            );
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) {
                sb.append(line);
            }
            reader.close();
            return new JSONObject(sb.toString());
        } catch (Exception ignored) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private JSONObject readLocalRosterFile() {
        try {
            File file = new File(ROSTER_FILE_PATH);
            if (!file.isFile()) {
                return null;
            }
            FileInputStream fis = new FileInputStream(file);
            byte[] data = new byte[(int) file.length()];
            int read = 0;
            while (read < data.length) {
                int chunk = fis.read(data, read, data.length - read);
                if (chunk < 0) {
                    break;
                }
                read += chunk;
            }
            fis.close();
            return new JSONObject(new String(data, 0, read, StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            return null;
        }
    }

    private void applyRosterPayload(JSONObject payload, boolean append, boolean fromCache) {
        if (payload == null) {
            statusBanner.setText(
                    users.isEmpty()
                            ? "Workstation USB link unavailable for " + gateId + ". Tap Refresh."
                            : "Could not fetch additional records right now."
            );
            fetchMoreBtn.setVisibility(hasMore ? View.VISIBLE : View.GONE);
            fetchMoreBtn.setEnabled(hasMore);
            return;
        }
        String respGate = payload.optString("gate_id", "");
        if (!respGate.isEmpty() && !"null".equalsIgnoreCase(respGate)) {
            gateId = respGate.toUpperCase();
        }
        String respWks = payload.optString("workstation_code", "");
        if (!respWks.isEmpty() && !"null".equalsIgnoreCase(respWks)) {
            workstationCode = respWks.toUpperCase();
        }
        if (!append) {
            users.clear();
            seenKeys.clear();
        }
        JSONArray items = payload.optJSONArray("items");
        if (items != null) {
            for (int i = 0; i < items.length(); i++) {
                JSONObject obj = items.optJSONObject(i);
                if (obj == null) {
                    continue;
                }
                PunchUser item = new PunchUser(
                        obj.optString("employee_id", ""),
                        obj.optString("employee_name", "Unknown User"),
                        obj.optString("display_pass_code", ""),
                        obj.isNull("identity_id") ? "" : obj.optString("identity_id", ""),
                        obj.optString("gate_id", gateId),
                        obj.optString("time_short", ""),
                        obj.optString("decision", "ACCEPTED_IN"),
                        obj.optString("resulting_presence", ""),
                        obj.optString("device_display_name", "")
                );
                if (!seenKeys.contains(item.uniqueKey)) {
                    seenKeys.add(item.uniqueKey);
                    users.add(item);
                }
            }
        }
        hasMore = payload.optBoolean("has_more", false);
        totalCount = Math.max(payload.optInt("total_count", users.size()), users.size());

        headerSubtitle.setText(
                "Gate: " + gateId + " · " + workstationCode + " · Showing " + users.size()
                        + (totalCount > users.size() ? " of " + totalCount : "")
        );
        if (users.isEmpty()) {
            statusBanner.setText("No recent punch-in users at " + gateId + " yet.");
        } else {
            statusBanner.setText(
                    (fromCache ? "Offline cache" : "Live USB sync")
                            + ": Tap a user below to arm SC806 & start BA check."
            );
        }
        fetchMoreBtn.setVisibility(hasMore ? View.VISIBLE : View.GONE);
        fetchMoreBtn.setEnabled(hasMore);
        adapter.notifyDataSetChanged();
    }

    private void armUserAndProceed(final PunchUser user) {
        isLoading = true;
        statusBanner.setText("Arming " + user.employeeName + " for BA Check...");
        executor.execute(new Runnable() {
            @Override
            public void run() {
                boolean armedViaHttp = postArmToWorkstation(user);
                if (!armedViaHttp) {
                    writeActiveSessionFallback(user);
                }
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        Toast.makeText(
                                PunchPopupActivity.this,
                                "Armed: " + user.employeeName + " — Blow into SC806 now",
                                Toast.LENGTH_LONG
                        ).show();
                        launchVendorBaAndFinish();
                    }
                });
            }
        });
    }

    private boolean postArmToWorkstation(PunchUser user) {
        HttpURLConnection conn = null;
        try {
            JSONObject body = new JSONObject();
            body.put("employee_id", user.employeeId);
            if (!user.identityId.isEmpty()) {
                body.put("identity_id", user.identityId);
            }
            body.put("display_pass_code", user.passCode);
            body.put("employee_name", user.employeeName);
            body.put("source_frt_id", user.gateId.isEmpty() ? gateId : user.gateId);

            conn = (HttpURLConnection) new URL(EDGE_BASE_URL + "/api/breathalyzer/arm").openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(2500);
            conn.setReadTimeout(3500);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            OutputStream os = conn.getOutputStream();
            os.write(bytes);
            os.flush();
            os.close();
            int code = conn.getResponseCode();
            return code >= 200 && code < 300;
        } catch (Exception ignored) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private void writeActiveSessionFallback(PunchUser user) {
        try {
            JSONObject sessionObj = new JSONObject();
            sessionObj.put("session_uid", "BS-" + System.currentTimeMillis() + "-" + user.employeeId);
            sessionObj.put("employee_id", user.employeeId);
            sessionObj.put("display_pass_code", user.passCode);
            sessionObj.put("employee_name", user.employeeName);
            if (!user.identityId.isEmpty()) {
                sessionObj.put("identity_id", user.identityId);
            }
            sessionObj.put("gate_id", user.gateId.isEmpty() ? gateId : user.gateId);
            File out = new File(ACTIVE_SESSION_PATH);
            File parent = out.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            FileOutputStream fos = new FileOutputStream(out);
            fos.write(sessionObj.toString(2).getBytes(StandardCharsets.UTF_8));
            fos.flush();
            fos.close();
        } catch (Exception ignored) {
            // Non-fatal fallback
        }
    }

    private void launchVendorBaAndFinish() {
        Intent baIntent = getPackageManager().getLaunchIntentForPackage("com.justec.launcher");
        if (baIntent != null) {
            baIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            startActivity(baIntent);
        }
        finish();
    }

    private final class PunchAdapter extends BaseAdapter {
        @Override
        public int getCount() {
            return users.size();
        }

        @Override
        public Object getItem(int position) {
            return users.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            LinearLayout row;
            TextView titleView;
            TextView metaView;
            if (convertView instanceof LinearLayout) {
                row = (LinearLayout) convertView;
                titleView = (TextView) row.getChildAt(0);
                metaView = (TextView) row.getChildAt(1);
            } else {
                row = new LinearLayout(PunchPopupActivity.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(dp(8), dp(10), dp(8), dp(10));

                titleView = new TextView(PunchPopupActivity.this);
                titleView.setTextColor(Color.parseColor("#0F172A"));
                titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
                titleView.setTypeface(Typeface.DEFAULT_BOLD);
                titleView.setSingleLine(true);
                titleView.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(titleView);

                metaView = new TextView(PunchPopupActivity.this);
                metaView.setTextColor(Color.parseColor("#475569"));
                metaView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
                metaView.setPadding(0, dp(2), 0, 0);
                row.addView(metaView);
            }

            PunchUser user = users.get(position);
            titleView.setText((position + 1) + ". " + user.employeeName);
            String passPart = user.passCode.isEmpty() ? user.employeeId : user.passCode;
            String timePart = user.timeShort.isEmpty() ? "--:--" : user.timeShort + " IST";
            String devPart = user.deviceName.isEmpty() ? "" : "  ·  " + user.deviceName;
            metaView.setText(
                    "[" + user.directionTag() + "]  Pass: " + passPart
                            + "  ·  " + timePart + "  ·  " + user.gateId + devPart
            );
            return row;
        }
    }
}
