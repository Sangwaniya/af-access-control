package com.afs.breathcapsule;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.DisplayMetrics;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.FrameLayout;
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
import java.lang.reflect.Constructor;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class FloatingBaOverlayService extends Service {
    public static final String ACTION_SYNC_FROM_BROADCAST = "com.afs.breathcapsule.SYNC_FROM_BROADCAST";
    public static final String ACTION_EXPAND_POPUP = "com.afs.breathcapsule.EXPAND_POPUP";
    public static final String ACTION_LIVE_TEST_CAPTURED = "com.afs.breathcapsule.LIVE_TEST_CAPTURED";

    private static final String EDGE_BASE_URL = "http://127.0.0.1:8000";
    private static final String ROSTER_FILE_PATH = "/sdcard/user/afs_roster.json";
    private static final String ACTIVE_SESSION_PATH = "/sdcard/user/afs_active_session.json";
    private static final String LOCAL_RECORDS_PATH = "/sdcard/user/afs_ba_records.json";
    private static final String TEST_RECORD_XLS_PATH = "/sdcard/user/test_record.xls";
    private static final String PENDING_CAPTURES_PATH = "/sdcard/user/afs_pending_captures.json";
    private static final int PAGE_SIZE = 10;
    private static final int NOTIF_ID = 1086;
    private static final String CHANNEL_ID = "afs_ba_overlay";
    private static final int MAX_BRIDGE_MISSES_BEFORE_HIDE = 3;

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
            this.uniqueKey = !identityId.isEmpty()
                    ? identityId
                    : (!passCode.isEmpty() ? passCode : employeeId);
        }

        String directionTag() {
            if ("ACCEPTED_OUT".equals(decision)
                    || ("DUPLICATE_IGNORED".equals(decision) && "OUTSIDE".equals(resultingPresence))) {
                return "OUT";
            }
            return "IN";
        }
    }

    private static final class BaRecordItem {
        final String id;
        final String subjectName;
        final String subjectCode;
        final String gateId;
        final double bac;
        final String result;
        final String testMode;
        final String timeShort;

        BaRecordItem(
                String id,
                String subjectName,
                String subjectCode,
                String gateId,
                double bac,
                String result,
                String testMode,
                String timeShort) {
            this.id = id;
            this.subjectName = subjectName;
            this.subjectCode = subjectCode;
            this.gateId = gateId;
            this.bac = bac;
            this.result = result;
            this.testMode = testMode;
            this.timeShort = timeShort;
        }
    }

    private final List<PunchUser> users = new ArrayList<>();
    private final Set<String> seenKeys = new HashSet<>();
    private final List<BaRecordItem> baRecords = new ArrayList<>();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    private WindowManager windowManager;
    private View pillView;
    private WindowManager.LayoutParams pillParams;
    private GradientDrawable pillBg;
    private TextView pillTitle;
    private TextView pillSubtitle;

    private FrameLayout expandedView;
    private WindowManager.LayoutParams expandedParams;
    private TextView headerTitle;
    private TextView headerSubtitle;
    private Button usersTabBtn;
    private Button recordsTabBtn;
    private LinearLayout armedBanner;
    private TextView armedBannerText;
    private TextView statusBanner;
    private ListView listView;
    private TextView emptyListView;
    private Button fetchMoreBtn;
    private Button refreshBtn;
    private Button closeBtn;
    private PunchAdapter adapter;
    private RecordsAdapter recordsAdapter;

    private String gateId = "G2_MAIN";
    private String workstationCode = "WKS-GATE";
    private String punchDirection = "IN";
    private int disconnectGraceSec = 300;
    private long disconnectedAtMs = 0L;
    private volatile boolean bridgeOnline = true;
    private volatile boolean reSyncArmedInFlight = false;
    private volatile boolean flushPendingInFlight = false;
    private int knownTotalCount = 0;
    private boolean hasMore = false;
    private boolean isLoading = false;
    private boolean isExpanded = false;
    private boolean showingRecordsTab = false;
    private boolean receiverRegistered = false;
    private boolean usbReceiverRegistered = false;
    private volatile int consecutiveBridgeFailures = 0;
    private boolean pingInFlight = false;

    private String armedEmployeeId = null;
    private String armedEmployeeName = null;
    private String armedPassCode = null;
    private String armedIdentityId = null;
    private String armedSessionUid = null;
    private long armedAtMs = 0L;
    private String lastEventNote = null;
    private boolean lastWarningMode = false;

    private String lastXlsSignature = null;
    private long lastRosterModified = -1L;
    private boolean syncInFlight = false;

    private final BroadcastReceiver internalReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            handleIncomingIntent(intent);
        }
    };

    private final BroadcastReceiver usbDisconnectReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null || intent.getAction() == null) {
                return;
            }
            String act = intent.getAction();
            if (Intent.ACTION_POWER_DISCONNECTED.equals(act)) {
                markDisconnectedState();
            } else if (Intent.ACTION_POWER_CONNECTED.equals(act)) {
                markReconnectedState();
            } else if ("android.hardware.usb.action.USB_STATE".equals(act)) {
                if (intent.getBooleanExtra("connected", true)) {
                    markReconnectedState();
                } else {
                    markDisconnectedState();
                }
            }
        }
    };

    private final Runnable watchRunnable = new Runnable() {
        @Override
        public void run() {
            checkDeviceFilesAndSync();
            mainHandler.postDelayed(this, 1500L);
        }
    };

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        startForegroundCompat();

        if (!Settings.canDrawOverlays(this)) {
            Intent fallback = new Intent(this, PunchPopupActivity.class);
            fallback.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            fallback.putExtra("needs_overlay_permission", true);
            startActivity(fallback);
            stopSelf();
            return;
        }

        windowManager = (WindowManager) getSystemService(WINDOW_SERVICE);
        readLocalRosterMetadataSync();
        readLocalActiveSessionSync();
        lastXlsSignature = getFileSignature(TEST_RECORD_XLS_PATH);

        attachFloatingPill();

        if (!receiverRegistered) {
            registerReceiver(
                    internalReceiver,
                    new IntentFilter(RosterBroadcastReceiver.ACTION_INTERNAL_REFRESH)
            );
            receiverRegistered = true;
        }
        if (!usbReceiverRegistered) {
            IntentFilter usbFilter = new IntentFilter();
            usbFilter.addAction(Intent.ACTION_POWER_DISCONNECTED);
            usbFilter.addAction(Intent.ACTION_POWER_CONNECTED);
            usbFilter.addAction("android.hardware.usb.action.USB_STATE");
            registerReceiver(usbDisconnectReceiver, usbFilter);
            usbReceiverRegistered = true;
        }
        mainHandler.postDelayed(watchRunnable, 1500L);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (!Settings.canDrawOverlays(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (pillView == null && windowManager != null) {
            attachFloatingPill();
        }
        handleIncomingIntent(intent);
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        mainHandler.removeCallbacks(watchRunnable);
        if (receiverRegistered) {
            unregisterReceiver(internalReceiver);
            receiverRegistered = false;
        }
        if (usbReceiverRegistered) {
            unregisterReceiver(usbDisconnectReceiver);
            usbReceiverRegistered = false;
        }
        detachExpandedView();
        detachPillView();
        executor.shutdownNow();
        super.onDestroy();
    }

    private void startForegroundCompat() {
        try {
            Notification notif;
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
                if (nm != null) {
                    Class<?> chCls = Class.forName("android.app.NotificationChannel");
                    Constructor<?> chCtor = chCls.getConstructor(String.class, CharSequence.class, int.class);
                    Object ch = chCtor.newInstance(CHANNEL_ID, "AFS BA Gate Selector", 2);
                    NotificationManager.class.getMethod("createNotificationChannel", chCls).invoke(nm, ch);
                }
                Constructor<Notification.Builder> nbCtor =
                        Notification.Builder.class.getConstructor(Context.class, String.class);
                Notification.Builder nb = nbCtor.newInstance(this, CHANNEL_ID);
                notif = buildBaseNotification(nb);
            } else {
                notif = buildBaseNotification(new Notification.Builder(this));
            }
            startForeground(NOTIF_ID, notif);
        } catch (Exception ignored) {
            try {
                Notification fallback = buildBaseNotification(new Notification.Builder(this));
                startForeground(NOTIF_ID, fallback);
            } catch (Exception ignored2) {
                // Non-fatal on restricted devices
            }
        }
    }

    private Notification buildBaseNotification(Notification.Builder builder) {
        Intent tapIntent = new Intent(this, PunchPopupActivity.class);
        PendingIntent pi = PendingIntent.getActivity(
                this,
                0,
                tapIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? 0x04000000 : 0)
        );
        return builder
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("AFS BA Gate Selector")
                .setContentText("Floating BA user selector active inside BR (" + gateId + ")")
                .setContentIntent(pi)
                .setOngoing(true)
                .build();
    }

    private void handleIncomingIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        if (ACTION_LIVE_TEST_CAPTURED.equals(intent.getAction())) {
            double bac = intent.getDoubleExtra("bac_mg_per_100ml", 0.0);
            String mode = intent.getStringExtra("test_mode");
            long capMs = intent.getLongExtra("captured_ms", System.currentTimeMillis());
            triggerLiveCaptureToWorkstation(
                    bac,
                    mode != null && !mode.isEmpty() ? mode : "Passive",
                    capMs
            );
            return;
        }
        boolean gateChanged = false;
        String extraGate = intent.getStringExtra("gate_id");
        if (extraGate != null && !extraGate.trim().isEmpty()) {
            String nextGate = extraGate.trim().toUpperCase();
            if (!nextGate.equals(gateId)) {
                gateId = nextGate;
                gateChanged = true;
            }
        }
        String extraWks = intent.getStringExtra("workstation_code");
        if (extraWks != null && !extraWks.trim().isEmpty()) {
            workstationCode = extraWks.trim().toUpperCase();
        }
        String extraDir = intent.getStringExtra("punch_direction");
        if (extraDir != null && !extraDir.trim().isEmpty()) {
            String nextDir = extraDir.trim().toUpperCase();
            if (!nextDir.equals(punchDirection)) {
                punchDirection = nextDir;
                gateChanged = true;
            }
        }
        if (intent.hasExtra("disconnect_grace_sec")) {
            disconnectGraceSec = Math.max(0, Math.min(3600, intent.getIntExtra("disconnect_grace_sec", 300)));
        }
        if (intent.hasExtra("roster_count")) {
            int cnt = intent.getIntExtra("roster_count", 0);
            if (cnt >= 0) {
                knownTotalCount = Math.max(cnt, knownTotalCount);
            }
        }
        if (intent.hasExtra("armed_active")) {
            boolean armedActive = intent.getBooleanExtra("armed_active", false);
            if (armedActive) {
                String empName = intent.getStringExtra("armed_employee_name");
                String pass = intent.getStringExtra("armed_pass_code");
                if (empName != null && !empName.trim().isEmpty()) {
                    armedEmployeeName = empName.trim();
                    armedPassCode = pass != null ? pass.trim() : "";
                    armedAtMs = System.currentTimeMillis();
                }
            } else {
                clearArmedLocalState();
            }
        }
        String note = intent.getStringExtra("event_note");
        if (note != null && !note.trim().isEmpty() && !note.toLowerCase(Locale.ROOT).contains("without")) {
            lastEventNote = note.trim();
            lastWarningMode = false;
        }

        updatePillUi();
        if (intent.getBooleanExtra("records_updated", false) && isExpanded && showingRecordsTab) {
            loadRecords();
        } else if (gateChanged && isExpanded && !showingRecordsTab) {
            loadPage(0, false);
        } else if (isExpanded) {
            updateExpandedHeaderAndBanner();
            if (adapter != null) {
                adapter.notifyDataSetChanged();
            }
        }

        boolean autoExpand = intent.getBooleanExtra("auto_expand", false)
                || ACTION_EXPAND_POPUP.equals(intent.getAction());
        if (intent.getBooleanExtra("refresh_over_http", false) && !autoExpand) {
            refreshOverHttpInBackground();
        }
        if (autoExpand) {
            openExpandedPopup();
        }
    }

    private void refreshOverHttpInBackground() {
        executor.execute(new Runnable() {
            @Override
            public void run() {
                final JSONObject rosterPayload = fetchFromUsbBridge(0);
                final JSONObject recPayload = fetchRecordsFromUsbBridge();
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        if (rosterPayload != null) {
                            applyRosterPayload(rosterPayload, false, false);
                        }
                        if (recPayload != null) {
                            applyRecordsPayload(recPayload, false);
                        }
                    }
                });
            }
        });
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

    private int overlayWindowType() {
        return Build.VERSION.SDK_INT >= 26
                ? 2038
                : WindowManager.LayoutParams.TYPE_PHONE;
    }

    private void attachFloatingPill() {
        if (windowManager == null || pillView != null) {
            return;
        }
        DisplayMetrics dm = getResources().getDisplayMetrics();

        LinearLayout container = new LinearLayout(this);
        container.setOrientation(LinearLayout.VERTICAL);
        container.setPadding(dp(12), dp(8), dp(12), dp(8));
        container.setElevation(dp(8));

        pillBg = new GradientDrawable();
        pillBg.setCornerRadius(dp(20));
        pillBg.setColor(Color.parseColor("#0F2744"));
        pillBg.setStroke(dp(2), Color.parseColor("#38BDF8"));
        container.setBackground(pillBg);

        pillTitle = new TextView(this);
        pillTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        pillTitle.setTypeface(Typeface.DEFAULT_BOLD);
        pillTitle.setSingleLine(true);
        pillTitle.setMaxWidth(dp(170));
        pillTitle.setEllipsize(TextUtils.TruncateAt.END);
        container.addView(pillTitle);

        pillSubtitle = new TextView(this);
        pillSubtitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        pillSubtitle.setSingleLine(true);
        pillSubtitle.setMaxWidth(dp(170));
        pillSubtitle.setEllipsize(TextUtils.TruncateAt.END);
        pillSubtitle.setPadding(0, dp(1), 0, 0);
        container.addView(pillSubtitle);

        pillView = container;

        pillParams = new WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                overlayWindowType(),
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                        | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                PixelFormat.TRANSLUCENT
        );
        pillParams.gravity = Gravity.TOP | Gravity.START;
        pillParams.x = Math.max(dp(8), dm.widthPixels - dp(178));
        pillParams.y = dp(68);

        pillView.setOnTouchListener(new View.OnTouchListener() {
            private int startX;
            private int startY;
            private float touchStartX;
            private float touchStartY;
            private boolean moved;

            @Override
            public boolean onTouch(View v, MotionEvent event) {
                switch (event.getAction()) {
                    case MotionEvent.ACTION_DOWN:
                        startX = pillParams.x;
                        startY = pillParams.y;
                        touchStartX = event.getRawX();
                        touchStartY = event.getRawY();
                        moved = false;
                        return true;
                    case MotionEvent.ACTION_MOVE:
                        float dx = event.getRawX() - touchStartX;
                        float dy = event.getRawY() - touchStartY;
                        if (Math.abs(dx) > dp(8) || Math.abs(dy) > dp(8)) {
                            moved = true;
                        }
                        if (moved) {
                            DisplayMetrics metrics = getResources().getDisplayMetrics();
                            int maxX = Math.max(0, metrics.widthPixels - Math.max(v.getWidth(), dp(120)));
                            int maxY = Math.max(dp(20), metrics.heightPixels - Math.max(v.getHeight(), dp(48)) - dp(12));
                            pillParams.x = Math.max(0, Math.min(maxX, startX + Math.round(dx)));
                            pillParams.y = Math.max(dp(16), Math.min(maxY, startY + Math.round(dy)));
                            try {
                                windowManager.updateViewLayout(pillView, pillParams);
                            } catch (Exception ignored) {
                                // Ignore layout race
                            }
                        }
                        return true;
                    case MotionEvent.ACTION_UP:
                        if (!moved) {
                            openExpandedPopup();
                        }
                        return true;
                    default:
                        return false;
                }
            }
        });

        updatePillUi();
        try {
            windowManager.addView(pillView, pillParams);
        } catch (Exception ignored) {
            pillView = null;
        }
    }

    private void markDisconnectedState() {
        if (disconnectedAtMs == 0L) {
            disconnectedAtMs = System.currentTimeMillis();
        }
        bridgeOnline = false;
        updatePillUi();
        if (isExpanded) {
            updateExpandedHeaderAndBanner();
        }
    }

    private void markReconnectedState() {
        boolean wasOffline = !bridgeOnline || disconnectedAtMs > 0L;
        disconnectedAtMs = 0L;
        consecutiveBridgeFailures = 0;
        bridgeOnline = true;
        updatePillUi();
        if (wasOffline) {
            pingWorkstationBridgeAsync();
        }
    }

    private void updatePillUi() {
        if (pillTitle == null || pillSubtitle == null || pillBg == null) {
            return;
        }
        if (armedEmployeeName != null && !armedEmployeeName.isEmpty()) {
            pillBg.setColor(Color.parseColor("#065F46"));
            pillBg.setStroke(dp(2), Color.parseColor(bridgeOnline ? "#34D399" : "#F59E0B"));
            pillTitle.setTextColor(Color.parseColor("#A7F3D0"));
            pillTitle.setText(bridgeOnline ? "ARMED · Blow Now" : "ARMED · Sync Hold");
            pillSubtitle.setTextColor(Color.WHITE);
            String passPart = (armedPassCode != null && !armedPassCode.isEmpty())
                    ? " (" + armedPassCode + ")"
                    : "";
            pillSubtitle.setText(armedEmployeeName + passPart);
        } else {
            pillBg.setColor(Color.parseColor("#0F2744"));
            pillBg.setStroke(
                    dp(2),
                    Color.parseColor(bridgeOnline ? "#38BDF8" : "#F59E0B")
            );
            pillTitle.setTextColor(Color.parseColor("#F8FAFC"));
            pillTitle.setText("BA · " + gateId);
            if (!bridgeOnline && disconnectedAtMs > 0L) {
                pillSubtitle.setTextColor(Color.parseColor("#FDE047"));
                if (disconnectGraceSec <= 0) {
                    pillSubtitle.setText("USB Off · Manual Hide");
                } else {
                    long elapsed = Math.max(0L, (System.currentTimeMillis() - disconnectedAtMs) / 1000L);
                    long rem = Math.max(0L, disconnectGraceSec - elapsed);
                    pillSubtitle.setText("USB Off · Hold " + rem + "s");
                }
            } else {
                pillSubtitle.setTextColor(Color.parseColor("#FDE047"));
                pillSubtitle.setText("Tap to Select User");
            }
        }
    }

    private void openExpandedPopup() {
        if (windowManager == null) {
            return;
        }
        if (!isExpanded) {
            buildAndAttachExpandedOverlay();
        }
        updateExpandedHeaderAndBanner();
        if (showingRecordsTab) {
            loadRecords();
        } else {
            loadPage(0, false);
        }
    }

    private void closeExpandedPopup() {
        detachExpandedView();
        isExpanded = false;
        if (pillView != null) {
            pillView.setVisibility(View.VISIBLE);
        }
        updatePillUi();
    }

    private void buildAndAttachExpandedOverlay() {
        detachExpandedView();
        DisplayMetrics dm = getResources().getDisplayMetrics();

        expandedView = new FrameLayout(this) {
            @Override
            public boolean dispatchKeyEvent(KeyEvent event) {
                if (event.getKeyCode() == KeyEvent.KEYCODE_BACK
                        && event.getAction() == KeyEvent.ACTION_UP) {
                    closeExpandedPopup();
                    return true;
                }
                return super.dispatchKeyEvent(event);
            }
        };
        expandedView.setBackgroundColor(Color.parseColor("#660F172A"));
        expandedView.setFocusableInTouchMode(true);
        expandedView.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeExpandedPopup();
            }
        });

        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setClickable(true);
        card.setPadding(dp(12), dp(12), dp(12), dp(12));
        card.setElevation(dp(12));
        GradientDrawable cardBg = new GradientDrawable();
        cardBg.setColor(Color.WHITE);
        cardBg.setCornerRadius(dp(14));
        card.setBackground(cardBg);

        // Header
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable headerBg = new GradientDrawable();
        headerBg.setColor(Color.parseColor("#0F2744"));
        headerBg.setCornerRadius(dp(8));
        header.setBackground(headerBg);
        header.setPadding(dp(12), dp(10), dp(10), dp(10));

        LinearLayout headerTextCol = new LinearLayout(this);
        headerTextCol.setOrientation(LinearLayout.VERTICAL);

        headerTitle = new TextView(this);
        headerTitle.setTextColor(Color.WHITE);
        headerTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        headerTitle.setTypeface(Typeface.DEFAULT_BOLD);
        headerTitle.setText("Recent Gate Punch-Ins");
        headerTextCol.addView(headerTitle);

        headerSubtitle = new TextView(this);
        headerSubtitle.setTextColor(Color.parseColor("#CBD5E1"));
        headerSubtitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        headerSubtitle.setPadding(0, dp(2), 0, 0);
        headerTextCol.addView(headerSubtitle);

        LinearLayout.LayoutParams hdrColLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f
        );
        header.addView(headerTextCol, hdrColLp);

        Button hideBtn = makeButton("Hide", "#991B1B", Color.WHITE);
        hideBtn.setPadding(dp(8), dp(6), dp(8), dp(6));
        LinearLayout.LayoutParams hideLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        hideLp.rightMargin = dp(6);
        hideBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                stopSelf();
            }
        });
        header.addView(hideBtn, hideLp);

        Button topCloseBtn = makeButton("✕", "#1E3A5F", Color.WHITE);
        topCloseBtn.setMinWidth(dp(36));
        topCloseBtn.setMinimumWidth(dp(36));
        topCloseBtn.setPadding(dp(10), dp(6), dp(10), dp(6));
        topCloseBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeExpandedPopup();
            }
        });
        header.addView(topCloseBtn);
        card.addView(header);

        // Active Armed Subject Banner
        armedBanner = new LinearLayout(this);
        armedBanner.setOrientation(LinearLayout.HORIZONTAL);
        armedBanner.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable armedBg = new GradientDrawable();
        armedBg.setColor(Color.parseColor("#ECFDF5"));
        armedBg.setCornerRadius(dp(8));
        armedBg.setStroke(dp(1), Color.parseColor("#10B981"));
        armedBanner.setBackground(armedBg);
        armedBanner.setPadding(dp(10), dp(8), dp(8), dp(8));

        armedBannerText = new TextView(this);
        armedBannerText.setTextColor(Color.parseColor("#065F46"));
        armedBannerText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        armedBannerText.setTypeface(Typeface.DEFAULT_BOLD);
        LinearLayout.LayoutParams armedTxtLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f
        );
        armedTxtLp.rightMargin = dp(8);
        armedBanner.addView(armedBannerText, armedTxtLp);

        Button clearArmedBtn = makeButton("Clear", "#DC2626", Color.WHITE);
        clearArmedBtn.setPadding(dp(10), dp(6), dp(10), dp(6));
        clearArmedBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                clearArmedSelectionFromUser();
            }
        });
        armedBanner.addView(clearArmedBtn);

        LinearLayout.LayoutParams armedLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        armedLp.topMargin = dp(8);
        armedBanner.setVisibility(View.GONE);
        card.addView(armedBanner, armedLp);

        // Status Banner
        statusBanner = new TextView(this);
        statusBanner.setTextColor(Color.parseColor("#1E293B"));
        statusBanner.setBackgroundColor(Color.parseColor("#F1F5F9"));
        statusBanner.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        statusBanner.setPadding(dp(10), dp(7), dp(10), dp(7));
        LinearLayout.LayoutParams statusLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        statusLp.topMargin = dp(8);
        card.addView(statusBanner, statusLp);

        // Mode Switcher Tabs: [ Gate Users ] [ BA Records ]
        LinearLayout tabBar = new LinearLayout(this);
        tabBar.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams tabLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        tabLp.topMargin = dp(8);

        usersTabBtn = makeButton("Gate Users (10+)", "#1D4ED8", Color.WHITE);
        usersTabBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (showingRecordsTab) {
                    showingRecordsTab = false;
                    applyTabStyles();
                    updateExpandedHeaderAndBanner();
                    loadPage(0, false);
                }
            }
        });
        LinearLayout.LayoutParams utLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f
        );
        utLp.rightMargin = dp(6);
        tabBar.addView(usersTabBtn, utLp);

        recordsTabBtn = makeButton("BA Records", "#E2E8F0", Color.parseColor("#0F172A"));
        recordsTabBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (!showingRecordsTab) {
                    showingRecordsTab = true;
                    applyTabStyles();
                    updateExpandedHeaderAndBanner();
                    loadRecords();
                }
            }
        });
        LinearLayout.LayoutParams rtLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f
        );
        tabBar.addView(recordsTabBtn, rtLp);
        card.addView(tabBar, tabLp);

        // User / Records List
        listView = new ListView(this);
        listView.setDividerHeight(dp(1));
        adapter = new PunchAdapter();
        recordsAdapter = new RecordsAdapter();
        listView.setAdapter(showingRecordsTab ? recordsAdapter : adapter);
        applyTabStyles();
        listView.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int position, long id) {
                if (isLoading) {
                    return;
                }
                if (showingRecordsTab) {
                    if (position >= 0 && position < baRecords.size()) {
                        BaRecordItem rec = baRecords.get(position);
                        Toast.makeText(
                                FloatingBaOverlayService.this,
                                rec.subjectName + " (" + rec.subjectCode + "): "
                                        + String.format(Locale.US, "%.2f", rec.bac) + " mg (" + rec.result + ")",
                                Toast.LENGTH_LONG
                        ).show();
                    }
                    return;
                }
                if (position >= 0 && position < users.size()) {
                    armUserAndCollapse(users.get(position));
                }
            }
        });
        int listHeight = Math.min(dp(230), Math.max(dp(140), (int) (dm.heightPixels * 0.36f)));
        LinearLayout.LayoutParams listLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, listHeight
        );
        listLp.topMargin = dp(8);
        card.addView(listView, listLp);

        emptyListView = new TextView(this);
        emptyListView.setTextColor(Color.parseColor("#64748B"));
        emptyListView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        emptyListView.setGravity(Gravity.CENTER);
        emptyListView.setPadding(dp(12), dp(24), dp(12), dp(24));
        emptyListView.setVisibility(View.GONE);
        card.addView(emptyListView, listLp);

        // Footer Actions
        LinearLayout footer = new LinearLayout(this);
        footer.setOrientation(LinearLayout.HORIZONTAL);
        footer.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams footerLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        );
        footerLp.topMargin = dp(10);

        fetchMoreBtn = makeButton("Fetch More (+10)", "#1D4ED8", Color.WHITE);
        fetchMoreBtn.setVisibility(View.GONE);
        fetchMoreBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (!showingRecordsTab) {
                    loadPage(users.size(), true);
                }
            }
        });
        LinearLayout.LayoutParams moreLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.35f
        );
        moreLp.rightMargin = dp(6);
        footer.addView(fetchMoreBtn, moreLp);

        refreshBtn = makeButton("Refresh", "#E2E8F0", Color.parseColor("#0F172A"));
        refreshBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (showingRecordsTab) {
                    loadRecords();
                } else {
                    loadPage(0, false);
                }
            }
        });
        LinearLayout.LayoutParams refLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f
        );
        refLp.rightMargin = dp(6);
        footer.addView(refreshBtn, refLp);

        closeBtn = makeButton("Close", "#334155", Color.WHITE);
        closeBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeExpandedPopup();
            }
        });
        LinearLayout.LayoutParams clsLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 0.9f
        );
        footer.addView(closeBtn, clsLp);

        card.addView(footer, footerLp);

        int cardWidth = Math.min(dp(360), dm.widthPixels - dp(20));
        FrameLayout.LayoutParams cardLp = new FrameLayout.LayoutParams(
                cardWidth, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER
        );
        expandedView.addView(card, cardLp);

        expandedParams = new WindowManager.LayoutParams(
                WindowManager.LayoutParams.MATCH_PARENT,
                WindowManager.LayoutParams.MATCH_PARENT,
                overlayWindowType(),
                WindowManager.LayoutParams.FLAG_DIM_BEHIND,
                PixelFormat.TRANSLUCENT
        );
        expandedParams.dimAmount = 0.45f;

        try {
            windowManager.addView(expandedView, expandedParams);
            expandedView.requestFocus();
            isExpanded = true;
            if (pillView != null) {
                pillView.setVisibility(View.GONE);
            }
        } catch (Exception ignored) {
            expandedView = null;
            isExpanded = false;
        }
    }

    private void detachExpandedView() {
        if (windowManager != null && expandedView != null) {
            try {
                windowManager.removeView(expandedView);
            } catch (Exception ignored) {
                // Already removed
            }
            expandedView = null;
        }
    }

    private void detachPillView() {
        if (windowManager != null && pillView != null) {
            try {
                windowManager.removeView(pillView);
            } catch (Exception ignored) {
                // Already removed
            }
            pillView = null;
        }
    }

    private void applyTabStyles() {
        if (usersTabBtn != null) {
            styleButton(usersTabBtn, showingRecordsTab ? "#E2E8F0" : "#1D4ED8",
                    showingRecordsTab ? Color.parseColor("#0F172A") : Color.WHITE);
        }
        if (recordsTabBtn != null) {
            styleButton(recordsTabBtn, showingRecordsTab ? "#1D4ED8" : "#E2E8F0",
                    showingRecordsTab ? Color.WHITE : Color.parseColor("#0F172A"));
        }
        if (listView != null) {
            listView.setAdapter(showingRecordsTab ? recordsAdapter : adapter);
        }
    }

    private void styleButton(Button btn, String bgHex, int textColor) {
        btn.setTextColor(textColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.parseColor(bgHex));
        bg.setCornerRadius(dp(6));
        btn.setBackground(bg);
    }

    private Button makeButton(String text, String bgHex, int textColor) {
        Button btn = new Button(this);
        btn.setText(text);
        btn.setAllCaps(false);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        styleButton(btn, bgHex, textColor);
        btn.setPadding(dp(8), dp(8), dp(8), dp(8));
        return btn;
    }

    private void updateExpandedHeaderAndBanner() {
        if (!isExpanded) {
            return;
        }
        if (headerTitle != null) {
            headerTitle.setText(showingRecordsTab ? "Recent BA Test Records" : "Recent Gate Punch-Ins");
        }
        if (headerSubtitle != null) {
            String holdLabel = disconnectGraceSec <= 0 ? "Hold Manual" : "Hold " + disconnectGraceSec + "s";
            String linkLabel = bridgeOnline ? "USB Online" : "Reconnecting";
            if (showingRecordsTab) {
                headerSubtitle.setText(
                        "Gate: " + gateId + " · " + linkLabel + " · " + baRecords.size() + " checks"
                );
            } else {
                headerSubtitle.setText(
                        "Gate: " + gateId + " [" + punchDirection + "] · " + linkLabel + " (" + holdLabel + ") · "
                                + users.size() + (knownTotalCount > users.size() ? " of " + knownTotalCount : "")
                );
            }
        }
        if (armedBanner != null && armedBannerText != null) {
            if (armedEmployeeName != null && !armedEmployeeName.isEmpty()) {
                String passPart = (armedPassCode != null && !armedPassCode.isEmpty())
                        ? " (" + armedPassCode + ")"
                        : "";
                armedBannerText.setText(
                        "Selected: " + armedEmployeeName + passPart
                                + "\nBlow into BA now (auto-clears after test)"
                );
                armedBanner.setVisibility(View.VISIBLE);
            } else {
                armedBanner.setVisibility(View.GONE);
            }
        }
        if (statusBanner != null && lastEventNote != null && !lastEventNote.isEmpty()) {
            statusBanner.setText(lastEventNote);
            statusBanner.setBackgroundColor(
                    Color.parseColor(lastWarningMode ? "#FEF3C7" : "#F1F5F9")
            );
            statusBanner.setTextColor(
                    Color.parseColor(lastWarningMode ? "#92400E" : "#1E293B")
            );
        }
    }

    private void loadPage(final int offset, final boolean append) {
        if (isLoading) {
            return;
        }
        isLoading = true;
        if (fetchMoreBtn != null) fetchMoreBtn.setEnabled(false);
        if (refreshBtn != null) refreshBtn.setEnabled(false);
        if (statusBanner != null) {
            statusBanner.setBackgroundColor(Color.parseColor("#F1F5F9"));
            statusBanner.setTextColor(Color.parseColor("#1E293B"));
            statusBanner.setText(
                    append ? "Fetching more gate users..." : "Loading recent 10 at " + gateId + "..."
            );
        }

        executor.execute(new Runnable() {
            @Override
            public void run() {
                JSONObject payload = fetchFromUsbBridge(offset);
                boolean fromCache = false;
                if (payload == null && !append) {
                    payload = readJsonFile(ROSTER_FILE_PATH);
                    fromCache = true;
                }
                final JSONObject finalPayload = payload;
                final boolean finalFromCache = fromCache;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        if (refreshBtn != null) refreshBtn.setEnabled(true);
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
            consecutiveBridgeFailures = 0;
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

    private void loadRecords() {
        if (isLoading) {
            return;
        }
        isLoading = true;
        if (fetchMoreBtn != null) fetchMoreBtn.setVisibility(View.GONE);
        if (refreshBtn != null) refreshBtn.setEnabled(false);
        if (statusBanner != null) {
            statusBanner.setBackgroundColor(Color.parseColor("#F1F5F9"));
            statusBanner.setTextColor(Color.parseColor("#1E293B"));
            statusBanner.setText("Loading recent BA test records...");
        }
        executor.execute(new Runnable() {
            @Override
            public void run() {
                JSONObject payload = fetchRecordsFromUsbBridge();
                boolean fromCache = false;
                if (payload == null) {
                    payload = readJsonFile(LOCAL_RECORDS_PATH);
                    fromCache = true;
                }
                final JSONObject finalPayload = payload;
                final boolean finalFromCache = fromCache;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        if (refreshBtn != null) refreshBtn.setEnabled(true);
                        applyRecordsPayload(finalPayload, finalFromCache);
                    }
                });
            }
        });
    }

    private JSONObject fetchRecordsFromUsbBridge() {
        HttpURLConnection conn = null;
        try {
            String query = EDGE_BASE_URL + "/api/breathalyzer/recent_records?limit=25";
            conn = (HttpURLConnection) new URL(query).openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(2000);
            conn.setReadTimeout(3000);
            int code = conn.getResponseCode();
            if (code != 200) {
                return null;
            }
            consecutiveBridgeFailures = 0;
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

    private void applyRecordsPayload(JSONObject payload, boolean fromCache) {
        baRecords.clear();
        if (payload != null) {
            JSONArray items = payload.optJSONArray("items");
            if (items != null) {
                for (int i = 0; i < items.length(); i++) {
                    JSONObject obj = items.optJSONObject(i);
                    if (obj == null) continue;
                    baRecords.add(new BaRecordItem(
                            obj.optString("id", String.valueOf(i)),
                            obj.optString("subject_name", "Unknown"),
                            obj.optString("subject_code", ""),
                            obj.optString("gate_id", gateId),
                            obj.optDouble("bac_mg_per_100ml", 0.0),
                            obj.optString("result", "PASS_ZERO_BAC"),
                            obj.optString("test_mode", "USB"),
                            obj.optString("time_short", "")
                    ));
                }
            }
        }
        if (!isExpanded || !showingRecordsTab) {
            return;
        }
        updateExpandedHeaderAndBanner();
        if (listView != null && emptyListView != null) {
            if (baRecords.isEmpty()) {
                listView.setVisibility(View.GONE);
                emptyListView.setText("No BA tests recorded yet on this workstation.");
                emptyListView.setVisibility(View.VISIBLE);
            } else {
                emptyListView.setVisibility(View.GONE);
                listView.setVisibility(View.VISIBLE);
            }
        }
        if (statusBanner != null) {
            statusBanner.setText(
                    baRecords.isEmpty()
                            ? "Select a user first, then take a test (Active or Passive)."
                            : (fromCache ? "Cached BA records" : "Live BA records") + " · Latest " + baRecords.size() + " tests"
            );
        }
        if (recordsAdapter != null) {
            recordsAdapter.notifyDataSetChanged();
        }
    }

    private void applyRosterPayload(JSONObject payload, boolean append, boolean fromCache) {
        if (payload == null) {
            if (statusBanner != null) {
                statusBanner.setText(
                        users.isEmpty()
                                ? "Workstation USB link unavailable for " + gateId + ". Tap Refresh."
                                : "Could not fetch additional records right now."
                );
            }
            if (fetchMoreBtn != null) {
                fetchMoreBtn.setVisibility(hasMore ? View.VISIBLE : View.GONE);
                fetchMoreBtn.setEnabled(hasMore);
            }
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
        String respDir = payload.optString("punch_direction", "");
        if (!respDir.isEmpty() && !"null".equalsIgnoreCase(respDir)) {
            punchDirection = respDir.toUpperCase();
        }
        if (payload.has("disconnect_grace_sec")) {
            disconnectGraceSec = Math.max(0, Math.min(3600, payload.optInt("disconnect_grace_sec", disconnectGraceSec)));
        }
        if (payload.has("armed_session")) {
            JSONObject armedObj = payload.optJSONObject("armed_session");
            if (armedObj == null) {
                // Keep local selection intact if offline or unsynced; ping handles explicit clears.
            } else {
                String aName = armedObj.optString("employee_name", "");
                String aPass = armedObj.optString("display_pass_code", armedObj.optString("employee_id", ""));
                String aId = armedObj.isNull("identity_id") ? "" : armedObj.optString("identity_id", "");
                String aUid = armedObj.optString("session_uid", "");
                String aEmpId = armedObj.optString("employee_id", "");
                if (!aName.isEmpty()) {
                    armedEmployeeId = aEmpId;
                    armedEmployeeName = aName;
                    armedPassCode = aPass;
                    armedIdentityId = aId;
                    armedSessionUid = aUid;
                    armedAtMs = System.currentTimeMillis();
                }
            }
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
        knownTotalCount = Math.max(payload.optInt("total_count", users.size()), users.size());

        updatePillUi();
        updateExpandedHeaderAndBanner();

        if (!showingRecordsTab && listView != null && emptyListView != null) {
            if (users.isEmpty()) {
                listView.setVisibility(View.GONE);
                emptyListView.setText("No recent punch-in users at " + gateId + " yet.");
                emptyListView.setVisibility(View.VISIBLE);
            } else {
                emptyListView.setVisibility(View.GONE);
                listView.setVisibility(View.VISIBLE);
            }
        }
        if (!showingRecordsTab && statusBanner != null) {
            if (lastEventNote != null && !lastEventNote.isEmpty()) {
                statusBanner.setText(lastEventNote);
                statusBanner.setBackgroundColor(
                        Color.parseColor(lastWarningMode ? "#FEF3C7" : "#F1F5F9")
                );
                statusBanner.setTextColor(
                        Color.parseColor(lastWarningMode ? "#92400E" : "#1E293B")
                );
            } else if (users.isEmpty()) {
                statusBanner.setText("No recent punch-in users at " + gateId + " yet.");
            } else {
                statusBanner.setText(
                        (fromCache ? "Offline cache" : "Live USB sync")
                                + " · Tap a user to select & take test"
                );
            }
        }
        if (fetchMoreBtn != null) {
            boolean showMore = !showingRecordsTab && hasMore;
            fetchMoreBtn.setVisibility(showMore ? View.VISIBLE : View.GONE);
            fetchMoreBtn.setEnabled(showMore);
        }
        if (adapter != null) {
            adapter.notifyDataSetChanged();
        }
    }

    private void armUserAndCollapse(final PunchUser user) {
        isLoading = true;
        if (statusBanner != null) {
            statusBanner.setText("Selecting " + user.employeeName + " for BA test...");
        }
        executor.execute(new Runnable() {
            @Override
            public void run() {
                final String localUid = writeActiveSessionFallback(user);
                final String serverUid = bridgeOnline ? postArmToWorkstation(user, localUid) : "";
                final String resolvedUid = (serverUid != null && !serverUid.isEmpty()) ? serverUid : localUid;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        armedEmployeeId = user.employeeId;
                        armedEmployeeName = user.employeeName;
                        armedPassCode = user.passCode.isEmpty() ? user.employeeId : user.passCode;
                        armedIdentityId = user.identityId;
                        armedSessionUid = resolvedUid;
                        armedAtMs = System.currentTimeMillis();
                        lastEventNote = null;
                        lastWarningMode = false;
                        updatePillUi();
                        showingRecordsTab = false;
                        closeExpandedPopup();
                    }
                });
            }
        });
    }

    private void clearArmedSelectionFromUser() {
        isLoading = true;
        executor.execute(new Runnable() {
            @Override
            public void run() {
                deleteQueueOnWorkstation();
                deleteLocalActiveSessionFile();
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        isLoading = false;
                        clearArmedLocalState();
                        lastEventNote = "Selection cleared — select a user before testing.";
                        lastWarningMode = false;
                        updatePillUi();
                        updateExpandedHeaderAndBanner();
                        if (adapter != null) {
                            adapter.notifyDataSetChanged();
                        }
                    }
                });
            }
        });
    }

    private void clearArmedLocalState() {
        armedEmployeeId = null;
        armedEmployeeName = null;
        armedPassCode = null;
        armedIdentityId = null;
        armedSessionUid = null;
        armedAtMs = 0L;
    }

    private String postArmToWorkstation(PunchUser user, String preferredUid) {
        HttpURLConnection conn = null;
        try {
            JSONObject body = new JSONObject();
            if (preferredUid != null && !preferredUid.isEmpty()) {
                body.put("session_uid", preferredUid);
            }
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
            if (code >= 200 && code < 300) {
                consecutiveBridgeFailures = 0;
                BufferedReader reader = new BufferedReader(
                        new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8)
                );
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = reader.readLine()) != null) {
                    sb.append(line);
                }
                reader.close();
                return new JSONObject(sb.toString()).optString("session_uid", "");
            }
            return "";
        } catch (Exception ignored) {
            return "";
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private void deleteQueueOnWorkstation() {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(EDGE_BASE_URL + "/api/breathalyzer/queue").openConnection();
            conn.setRequestMethod("DELETE");
            conn.setConnectTimeout(2000);
            conn.setReadTimeout(3000);
            conn.getResponseCode();
        } catch (Exception ignored) {
            // Non-fatal fallback
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private String writeActiveSessionFallback(PunchUser user) {
        String uid = "BS-" + System.currentTimeMillis() + "-" + user.employeeId;
        try {
            JSONObject sessionObj = new JSONObject();
            sessionObj.put("session_uid", uid);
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
            return uid;
        } catch (Exception ignored) {
            return uid;
        }
    }

    private void deleteLocalActiveSessionFile() {
        try {
            File f = new File(ACTIVE_SESSION_PATH);
            if (f.exists()) {
                f.delete();
            }
        } catch (Exception ignored) {
            // Non-fatal
        }
    }

    private void readLocalRosterMetadataSync() {
        JSONObject obj = readJsonFile(ROSTER_FILE_PATH);
        if (obj == null) {
            return;
        }
        String g = obj.optString("gate_id", "");
        if (!g.isEmpty() && !"null".equalsIgnoreCase(g)) {
            gateId = g.toUpperCase();
        }
        String w = obj.optString("workstation_code", "");
        if (!w.isEmpty() && !"null".equalsIgnoreCase(w)) {
            workstationCode = w.toUpperCase();
        }
        String d = obj.optString("punch_direction", "");
        if (!d.isEmpty() && !"null".equalsIgnoreCase(d)) {
            punchDirection = d.toUpperCase();
        }
        if (obj.has("disconnect_grace_sec")) {
            disconnectGraceSec = Math.max(0, Math.min(3600, obj.optInt("disconnect_grace_sec", 300)));
        }
        knownTotalCount = obj.optInt("total_count", 0);
        JSONObject armed = obj.optJSONObject("armed_session");
        if (armed != null) {
            armedEmployeeId = armed.optString("employee_id", "");
            armedEmployeeName = armed.optString("employee_name", "");
            armedPassCode = armed.optString("display_pass_code", armed.optString("employee_id", ""));
            armedIdentityId = armed.isNull("identity_id") ? "" : armed.optString("identity_id", "");
            armedSessionUid = armed.optString("session_uid", "");
        }
        File rf = new File(ROSTER_FILE_PATH);
        if (rf.isFile()) {
            lastRosterModified = rf.lastModified();
        }
    }

    private void readLocalActiveSessionSync() {
        JSONObject sess = readJsonFile(ACTIVE_SESSION_PATH);
        if (sess == null) {
            return;
        }
        String aId = sess.optString("employee_id", "");
        String name = sess.optString("employee_name", "");
        if (!name.isEmpty()) {
            armedEmployeeId = aId;
            armedEmployeeName = name;
            armedPassCode = sess.optString("display_pass_code", sess.optString("employee_id", ""));
            armedIdentityId = sess.isNull("identity_id") ? "" : sess.optString("identity_id", "");
            armedSessionUid = sess.optString("session_uid", "");
        }
    }

    private JSONObject readJsonFile(String path) {
        try {
            File file = new File(path);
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

    private String getFileSignature(String path) {
        try {
            File f = new File(path);
            if (!f.exists()) {
                return "NONE";
            }
            return f.lastModified() + ":" + f.length();
        } catch (Exception ignored) {
            return "NONE";
        }
    }

    private void checkDeviceFilesAndSync() {
        pingWorkstationBridgeAsync();

        // Detect roster file update (gate/settings switch or new punches)
        File rf = new File(ROSTER_FILE_PATH);
        if (rf.isFile() && rf.lastModified() != lastRosterModified) {
            lastRosterModified = rf.lastModified();
            String prevGate = gateId;
            String prevDir = punchDirection;
            readLocalRosterMetadataSync();
            updatePillUi();
            if (isExpanded && !showingRecordsTab && (!prevGate.equals(gateId) || !prevDir.equals(punchDirection))) {
                loadPage(0, false);
            } else if (isExpanded) {
                updateExpandedHeaderAndBanner();
            }
        }

        // Detect test_record.xls change when SC806 writes or exports XLS
        String sig = getFileSignature(TEST_RECORD_XLS_PATH);
        if (lastXlsSignature == null) {
            lastXlsSignature = sig;
            return;
        }
        if (!"NONE".equals(sig) && !sig.equals(lastXlsSignature) && !syncInFlight) {
            triggerXlsSyncToWorkstation(sig);
        }
    }

    private void pingWorkstationBridgeAsync() {
        if (pingInFlight) {
            return;
        }
        pingInFlight = true;
        executor.execute(new Runnable() {
            @Override
            public void run() {
                HttpURLConnection conn = null;
                boolean reachable = false;
                JSONObject pingObj = null;
                try {
                    conn = (HttpURLConnection) new URL(EDGE_BASE_URL + "/api/breathalyzer/ping").openConnection();
                    conn.setRequestMethod("GET");
                    conn.setConnectTimeout(900);
                    conn.setReadTimeout(900);
                    if (conn.getResponseCode() == 200) {
                        reachable = true;
                        BufferedReader br = new BufferedReader(
                                new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8)
                        );
                        StringBuilder pb = new StringBuilder();
                        String pl;
                        while ((pl = br.readLine()) != null) {
                            pb.append(pl);
                        }
                        br.close();
                        pingObj = new JSONObject(pb.toString());
                    }
                } catch (Exception ignored) {
                    reachable = false;
                } finally {
                    if (conn != null) {
                        conn.disconnect();
                    }
                }
                if (reachable) {
                    consecutiveBridgeFailures = 0;
                } else {
                    consecutiveBridgeFailures += 1;
                }
                final int misses = consecutiveBridgeFailures;
                final boolean resolvedReachable = reachable;
                final JSONObject finalPing = pingObj;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        pingInFlight = false;
                        if (!resolvedReachable) {
                            if (misses >= MAX_BRIDGE_MISSES_BEFORE_HIDE) {
                                bridgeOnline = false;
                                if (disconnectedAtMs == 0L) {
                                    disconnectedAtMs = System.currentTimeMillis();
                                }
                                if (disconnectGraceSec > 0
                                        && (System.currentTimeMillis() - disconnectedAtMs) >= disconnectGraceSec * 1000L) {
                                    stopSelf();
                                    return;
                                }
                                updatePillUi();
                                if (isExpanded) {
                                    updateExpandedHeaderAndBanner();
                                }
                            }
                            return;
                        }

                        boolean reconnectedNow = !bridgeOnline || disconnectedAtMs > 0L;
                        disconnectedAtMs = 0L;
                        bridgeOnline = true;
                        if (finalPing != null) {
                            if (finalPing.has("disconnect_grace_sec")) {
                                disconnectGraceSec = Math.max(
                                        0,
                                        Math.min(3600, finalPing.optInt("disconnect_grace_sec", disconnectGraceSec))
                                );
                            }
                            String pingDir = finalPing.optString("punch_direction", "");
                            boolean dirChanged = !pingDir.isEmpty()
                                    && !"null".equalsIgnoreCase(pingDir)
                                    && !pingDir.equalsIgnoreCase(punchDirection);
                            if (dirChanged) {
                                punchDirection = pingDir.toUpperCase();
                            }
                            String pingGate = finalPing.optString("gate_id", "");
                            boolean gateChanged = !pingGate.isEmpty()
                                    && !"null".equalsIgnoreCase(pingGate)
                                    && !pingGate.equalsIgnoreCase(gateId);
                            if (gateChanged) {
                                gateId = pingGate.toUpperCase();
                            }

                            JSONObject serverArmed = finalPing.optJSONObject("armed_session");
                            boolean serverArmedActive = finalPing.optBoolean("armed_active", false);
                            String lastResolvedUid = finalPing.optString("last_resolved_session_uid", "");
                            if (serverArmedActive && serverArmed != null) {
                                String srvUid = serverArmed.optString("session_uid", "");
                                String srvName = serverArmed.optString("employee_name", "");
                                if (!srvName.isEmpty()
                                        && (armedEmployeeName == null
                                        || (!srvUid.isEmpty() && !srvUid.equals(armedSessionUid)
                                        && (System.currentTimeMillis() - armedAtMs) > 2500L))) {
                                    armedEmployeeId = serverArmed.optString("employee_id", "");
                                    armedEmployeeName = srvName;
                                    armedPassCode = serverArmed.optString("display_pass_code", armedEmployeeId);
                                    armedIdentityId = serverArmed.isNull("identity_id")
                                            ? ""
                                            : serverArmed.optString("identity_id", "");
                                    armedSessionUid = srvUid;
                                    armedAtMs = System.currentTimeMillis();
                                    writeActiveSessionObject(serverArmed);
                                }
                            } else if (!serverArmedActive && armedEmployeeName != null) {
                                if (armedSessionUid != null
                                        && !armedSessionUid.isEmpty()
                                        && armedSessionUid.equals(lastResolvedUid)) {
                                    clearArmedLocalState();
                                    deleteLocalActiveSessionFile();
                                } else if ((System.currentTimeMillis() - armedAtMs) > 2500L
                                        && !reSyncArmedInFlight
                                        && !syncInFlight) {
                                    syncArmedUserUpToWorkstationAsync();
                                }
                            }
                            if (reconnectedNow || dirChanged || gateChanged) {
                                updatePillUi();
                                if (isExpanded) {
                                    if (!showingRecordsTab && (reconnectedNow || dirChanged || gateChanged)) {
                                        loadPage(0, false);
                                    } else {
                                        updateExpandedHeaderAndBanner();
                                    }
                                    if (adapter != null) adapter.notifyDataSetChanged();
                                }
                            }
                        }
                        flushPendingCapturesIfAnyAsync();
                    }
                });
            }
        });
    }

    private void syncArmedUserUpToWorkstationAsync() {
        if (armedEmployeeName == null || reSyncArmedInFlight) {
            return;
        }
        reSyncArmedInFlight = true;
        final PunchUser snapUser = new PunchUser(
                armedEmployeeId != null ? armedEmployeeId : "",
                armedEmployeeName,
                armedPassCode != null ? armedPassCode : "",
                armedIdentityId != null ? armedIdentityId : "",
                gateId,
                "",
                "ACCEPTED_IN",
                "",
                ""
        );
        final String snapUid = armedSessionUid != null ? armedSessionUid : "";
        executor.execute(new Runnable() {
            @Override
            public void run() {
                String resUid = postArmToWorkstation(snapUser, snapUid);
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        reSyncArmedInFlight = false;
                        if (resUid != null && !resUid.isEmpty() && armedSessionUid == null) {
                            armedSessionUid = resUid;
                        }
                    }
                });
            }
        });
    }

    private void writeActiveSessionObject(JSONObject sessionObj) {
        try {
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
            // Non-fatal
        }
    }

    private void enqueuePendingCapture(JSONObject body) {
        try {
            JSONArray arr = readPendingCapturesArray();
            arr.put(body);
            File out = new File(PENDING_CAPTURES_PATH);
            File parent = out.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            FileOutputStream fos = new FileOutputStream(out);
            fos.write(arr.toString().getBytes(StandardCharsets.UTF_8));
            fos.flush();
            fos.close();
        } catch (Exception ignored) {
            // Non-fatal offline queue error
        }
    }

    private JSONArray readPendingCapturesArray() {
        try {
            File file = new File(PENDING_CAPTURES_PATH);
            if (!file.isFile()) {
                return new JSONArray();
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
            return new JSONArray(new String(data, 0, read, StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            return new JSONArray();
        }
    }

    private void writePendingCapturesArray(JSONArray arr) {
        try {
            File f = new File(PENDING_CAPTURES_PATH);
            if (arr.length() == 0) {
                if (f.exists()) f.delete();
                return;
            }
            FileOutputStream fos = new FileOutputStream(f);
            fos.write(arr.toString().getBytes(StandardCharsets.UTF_8));
            fos.flush();
            fos.close();
        } catch (Exception ignored) {
            // Non-fatal
        }
    }

    private JSONObject postLiveCaptureHttp(JSONObject body) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(EDGE_BASE_URL + "/api/breathalyzer/live_capture").openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(2500);
            conn.setReadTimeout(8000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            OutputStream os = conn.getOutputStream();
            os.write(body.toString().getBytes(StandardCharsets.UTF_8));
            os.flush();
            os.close();
            if (conn.getResponseCode() == 200) {
                consecutiveBridgeFailures = 0;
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
            }
        } catch (Exception ignored) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
        return null;
    }

    private void flushPendingCapturesIfAnyAsync() {
        if (flushPendingInFlight || !new File(PENDING_CAPTURES_PATH).isFile()) {
            return;
        }
        flushPendingInFlight = true;
        executor.execute(new Runnable() {
            @Override
            public void run() {
                JSONArray queue = readPendingCapturesArray();
                JSONArray remaining = new JSONArray();
                int flushed = 0;
                for (int i = 0; i < queue.length(); i++) {
                    JSONObject item = queue.optJSONObject(i);
                    if (item == null) continue;
                    if (remaining.length() > 0) {
                        remaining.put(item);
                        continue;
                    }
                    JSONObject res = postLiveCaptureHttp(item);
                    if (res != null) {
                        flushed++;
                    } else {
                        remaining.put(item);
                    }
                }
                writePendingCapturesArray(remaining);
                final int flushedCount = flushed;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        flushPendingInFlight = false;
                        if (flushedCount > 0 && isExpanded && showingRecordsTab) {
                            loadRecords();
                        }
                    }
                });
            }
        });
    }

    private void triggerLiveCaptureToWorkstation(
            final double bacMgPer100Ml,
            final String testMode,
            final long capturedMs) {
        if ((armedEmployeeId == null || armedEmployeeId.isEmpty())
                && (armedEmployeeName == null || armedEmployeeName.isEmpty())) {
            readLocalActiveSessionSync();
        }
        if ((armedEmployeeId == null || armedEmployeeId.isEmpty())
                && (armedEmployeeName == null || armedEmployeeName.isEmpty())) {
            // Silently ignore tests taken without selecting a user.
            return;
        }

        final String snapEmpId = armedPassCode != null && !armedPassCode.isEmpty()
                ? armedPassCode
                : (armedEmployeeId != null ? armedEmployeeId : "");
        final String snapName = armedEmployeeName != null ? armedEmployeeName : "";
        final String snapSessionUid = armedSessionUid != null ? armedSessionUid : "";
        final String snapGate = gateId;
        syncInFlight = true;
        executor.execute(new Runnable() {
            @Override
            public void run() {
                Date capDate = new Date(capturedMs);
                String dateStr = new SimpleDateFormat("yyyy/MM/dd", Locale.US).format(capDate);
                String timeStr = new SimpleDateFormat("HH:mm:ss", Locale.US).format(capDate);
                JSONObject body = new JSONObject();
                try {
                    body.put("value", bacMgPer100Ml);
                    body.put("test_mode", testMode);
                    body.put("date", dateStr);
                    body.put("time", timeStr);
                    if (!snapEmpId.isEmpty()) {
                        body.put("employee_id", snapEmpId);
                    }
                    if (!snapSessionUid.isEmpty()) {
                        body.put("session_uid", snapSessionUid);
                    }
                    body.put("source_frt_id", snapGate);
                    body.put("capture_source", "ACCESSIBILITY");
                } catch (Exception ignored) {
                    // Valid JSON keys
                }
                final JSONObject finalResp = postLiveCaptureHttp(body);
                if (finalResp == null) {
                    enqueuePendingCapture(body);
                }
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        syncInFlight = false;
                        if (finalResp != null) {
                            boolean saved = finalResp.optBoolean("saved_to_db", false);
                            boolean deduped = finalResp.optBoolean("deduplicated", false);
                            boolean ignoredUnarmed = finalResp.optBoolean("ignored_unarmed", false);
                            boolean cleared = finalResp.optBoolean("armed_cleared", false) || saved || deduped;
                            String speak = finalResp.optString("speak_text", "");
                            if (ignoredUnarmed) {
                                clearArmedLocalState();
                                deleteLocalActiveSessionFile();
                                updatePillUi();
                                if (isExpanded) updateExpandedHeaderAndBanner();
                                return;
                            }
                            if (cleared) {
                                clearArmedLocalState();
                                deleteLocalActiveSessionFile();
                                if (!deduped) {
                                    lastEventNote = !speak.isEmpty() && !"null".equalsIgnoreCase(speak)
                                            ? speak + " · Selection cleared."
                                            : "Test recorded — selection auto-cleared.";
                                    lastWarningMode = false;
                                }
                                updatePillUi();
                                if (isExpanded) {
                                    if (showingRecordsTab) {
                                        loadRecords();
                                    } else {
                                        updateExpandedHeaderAndBanner();
                                        if (adapter != null) adapter.notifyDataSetChanged();
                                    }
                                }
                            }
                        } else if (!snapName.isEmpty()) {
                            clearArmedLocalState();
                            deleteLocalActiveSessionFile();
                            lastEventNote = "Saved offline for " + snapName + " — will auto-sync on USB reconnect.";
                            lastWarningMode = false;
                            updatePillUi();
                            if (isExpanded) updateExpandedHeaderAndBanner();
                        }
                    }
                });
            }
        });
    }

    private void triggerXlsSyncToWorkstation(final String syncedSig) {
        if ((armedEmployeeId == null || armedEmployeeId.isEmpty())
                && (armedEmployeeName == null || armedEmployeeName.isEmpty())) {
            lastXlsSignature = syncedSig;
            return;
        }
        syncInFlight = true;
        executor.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    Thread.sleep(250L);
                } catch (InterruptedException ignored) {
                    // Continue
                }
                HttpURLConnection conn = null;
                JSONObject respObj = null;
                try {
                    conn = (HttpURLConnection) new URL(EDGE_BASE_URL + "/api/breathalyzer/sync").openConnection();
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(2500);
                    conn.setReadTimeout(15000);
                    conn.setDoOutput(true);
                    conn.getOutputStream().close();
                    if (conn.getResponseCode() == 200) {
                        consecutiveBridgeFailures = 0;
                        BufferedReader reader = new BufferedReader(
                                new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8)
                        );
                        StringBuilder sb = new StringBuilder();
                        String line;
                        while ((line = reader.readLine()) != null) {
                            sb.append(line);
                        }
                        reader.close();
                        respObj = new JSONObject(sb.toString());
                    }
                } catch (Exception ignored) {
                    // Fallback if offline
                } finally {
                    if (conn != null) {
                        conn.disconnect();
                    }
                }
                final JSONObject finalResp = respObj;
                mainHandler.post(new Runnable() {
                    @Override
                    public void run() {
                        syncInFlight = false;
                        if (finalResp != null) {
                            lastXlsSignature = syncedSig;
                            boolean armedCleared = finalResp.optBoolean("armed_cleared", false);
                            String note = finalResp.optString("event_note", "");
                            if (armedCleared) {
                                clearArmedLocalState();
                                deleteLocalActiveSessionFile();
                                if (!note.isEmpty() && !"null".equalsIgnoreCase(note)) {
                                    lastEventNote = note;
                                    lastWarningMode = false;
                                }
                                updatePillUi();
                                updateExpandedHeaderAndBanner();
                                if (adapter != null) adapter.notifyDataSetChanged();
                            }
                        } else if (armedEmployeeName != null) {
                            clearArmedLocalState();
                            deleteLocalActiveSessionFile();
                            lastEventNote = "Test finished — selection cleared. Select next user.";
                            lastWarningMode = false;
                            updatePillUi();
                            updateExpandedHeaderAndBanner();
                        }
                    }
                });
            }
        });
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
                row = new LinearLayout(FloatingBaOverlayService.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(dp(8), dp(10), dp(8), dp(10));

                titleView = new TextView(FloatingBaOverlayService.this);
                titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
                titleView.setTypeface(Typeface.DEFAULT_BOLD);
                titleView.setSingleLine(true);
                titleView.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(titleView);

                metaView = new TextView(FloatingBaOverlayService.this);
                metaView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
                metaView.setPadding(0, dp(2), 0, 0);
                row.addView(metaView);
            }

            PunchUser user = users.get(position);
            boolean isArmedRow = armedEmployeeName != null
                    && ((armedIdentityId != null && !armedIdentityId.isEmpty() && armedIdentityId.equals(user.identityId))
                    || armedEmployeeName.equals(user.employeeName));
            row.setBackgroundColor(
                    Color.parseColor(isArmedRow ? "#ECFDF5" : "#FFFFFF")
            );
            titleView.setTextColor(
                    Color.parseColor(isArmedRow ? "#065F46" : "#0F172A")
            );
            metaView.setTextColor(
                    Color.parseColor(isArmedRow ? "#047857" : "#475569")
            );
            titleView.setText((position + 1) + ". " + user.employeeName + (isArmedRow ? "  [ARMED]" : ""));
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

    private final class RecordsAdapter extends BaseAdapter {
        @Override
        public int getCount() {
            return baRecords.size();
        }

        @Override
        public Object getItem(int position) {
            return baRecords.get(position);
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
                row = new LinearLayout(FloatingBaOverlayService.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(dp(8), dp(9), dp(8), dp(9));

                titleView = new TextView(FloatingBaOverlayService.this);
                titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
                titleView.setTypeface(Typeface.DEFAULT_BOLD);
                titleView.setSingleLine(true);
                titleView.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(titleView);

                metaView = new TextView(FloatingBaOverlayService.this);
                metaView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
                metaView.setPadding(0, dp(2), 0, 0);
                row.addView(metaView);
            }

            BaRecordItem rec = baRecords.get(position);
            boolean isFail = !"PASS_ZERO_BAC".equals(rec.result);
            row.setBackgroundColor(Color.parseColor(isFail ? "#FEF2F2" : "#F8FAFC"));
            titleView.setTextColor(Color.parseColor(isFail ? "#991B1B" : "#0F172A"));
            metaView.setTextColor(Color.parseColor(isFail ? "#B91C1C" : "#475569"));

            String idPart = (rec.subjectCode != null && !rec.subjectCode.isEmpty())
                    ? " (" + rec.subjectCode + ")"
                    : "";
            String outcome = isFail ? "FAIL" : "PASS";
            titleView.setText(
                    (position + 1) + ". " + rec.subjectName + idPart
                            + " · " + String.format(Locale.US, "%.2f", rec.bac) + " mg [" + outcome + "]"
            );
            String timePart = rec.timeShort.isEmpty() ? "--:--" : rec.timeShort + " IST";
            metaView.setText(rec.testMode + "  ·  " + rec.gateId + "  ·  " + timePart);
            return row;
        }
    }
}
