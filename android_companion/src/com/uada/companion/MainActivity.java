package com.uada.companion;

import android.app.Activity;
import android.app.WallpaperManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.StatFs;
import android.util.Log;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

public class MainActivity extends Activity {
    private static final String TAG = "UadaCompanion";
    private EditText serverUrlInput;
    private EditText remotePromptInput;
    private TextView telemetryText;
    private TextView syncStatusText;
    private TextView remoteOutputText;
    private TextView focusStatusText;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.rgb(245, 245, 247));

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(48, 72, 48, 64);

        TextView header = new TextView(this);
        header.setText("UADA Companion");
        header.setTextColor(Color.rgb(29, 29, 31));
        header.setTextSize(28f);
        header.setTypeface(Typeface.DEFAULT_BOLD);

        TextView subtitle = new TextView(this);
        subtitle.setText(Build.MANUFACTURER + " " + Build.MODEL + " · Android " + Build.VERSION.RELEASE);
        subtitle.setTextColor(Color.rgb(110, 110, 115));
        subtitle.setTextSize(14f);
        subtitle.setPadding(0, 8, 0, 32);

        root.addView(header);
        root.addView(subtitle);

        // Card 1: Live Telemetry
        LinearLayout telemetryCard = makeCard("Device Health & Telemetry");
        telemetryText = new TextView(this);
        telemetryText.setTextColor(Color.rgb(29, 29, 31));
        telemetryText.setTextSize(14f);
        telemetryCard.addView(telemetryText);

        Button refreshBtn = makeButton("Refresh Telemetry", false);
        refreshBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                refreshTelemetry();
            }
        });
        telemetryCard.addView(refreshBtn);
        root.addView(telemetryCard);

        // Card 2: Control Plane Sync
        LinearLayout syncCard = makeCard("Control Plane Connection");
        serverUrlInput = new EditText(this);
        serverUrlInput.setText("http://100.122.197.85:8000");
        serverUrlInput.setTextColor(Color.rgb(29, 29, 31));
        serverUrlInput.setTextSize(13.5f);
        syncCard.addView(serverUrlInput);

        syncStatusText = new TextView(this);
        syncStatusText.setText("Ready to send outbound heartbeat to laptop control plane.");
        syncStatusText.setTextColor(Color.rgb(110, 110, 115));
        syncStatusText.setTextSize(13f);
        syncStatusText.setPadding(0, 8, 0, 16);
        syncCard.addView(syncStatusText);

        Button syncBtn = makeButton("Send Heartbeat", true);
        syncBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                sendHeartbeat();
            }
        });
        syncCard.addView(syncBtn);
        root.addView(syncCard);

        // Card 2B: Remote Control (Phone -> Laptop / All Devices)
        LinearLayout remoteCard = makeCard("Remote Device & AI Control");
        remotePromptInput = new EditText(this);
        remotePromptInput.setHint("e.g. Diagnose disk on win_local");
        remotePromptInput.setText("Diagnose disk on win_local");
        remotePromptInput.setTextColor(Color.rgb(29, 29, 31));
        remotePromptInput.setTextSize(13.5f);
        remoteCard.addView(remotePromptInput);

        Button runAiBtn = makeButton("Run AI Command on Control Plane", true);
        runAiBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                runRemoteAsk(remotePromptInput.getText().toString().trim());
            }
        });
        remoteCard.addView(runAiBtn);

        Button listDevsBtn = makeButton("List All Enrolled Devices", false);
        listDevsBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                fetchRemoteGet("/api/devices");
            }
        });
        remoteCard.addView(listDevsBtn);

        Button diagWinBtn = makeButton("Diagnose Windows Laptop (win_local)", false);
        diagWinBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                fetchRemoteGet("/api/devices/win_local/diagnostics");
            }
        });
        remoteCard.addView(diagWinBtn);

        remoteOutputText = new TextView(this);
        remoteOutputText.setText("Run any command above to control your laptop or other devices over Tailscale.");
        remoteOutputText.setTextColor(Color.rgb(71, 85, 105));
        remoteOutputText.setTextSize(12f);
        remoteOutputText.setPadding(0, 16, 0, 0);
        remoteCard.addView(remoteOutputText);
        root.addView(remoteCard);

        // Card 3: Screen-Time Guard
        LinearLayout focusCard = makeCard("Screen-Time Guard");
        focusStatusText = new TextView(this);
        focusStatusText.setTextColor(Color.rgb(29, 29, 31));
        focusStatusText.setTextSize(14f);
        focusCard.addView(focusStatusText);
        root.addView(focusCard);

        // Card 4: Live Wallpaper
        LinearLayout wpCard = makeCard("Dual Car Live Wallpaper");
        TextView wpDesc = new TextView(this);
        wpDesc.setText("Plays lock_wallpaper on Lock Screen and home_wallpaper on Home Screen, pausing automatically when inactive.");
        wpDesc.setTextColor(Color.rgb(110, 110, 115));
        wpDesc.setTextSize(13f);
        wpDesc.setPadding(0, 0, 0, 16);
        wpCard.addView(wpDesc);

        Button liveBtn = makeButton("Set Home & Lock Live Wallpaper", true);
        liveBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                launchLiveWallpaperPicker();
            }
        });
        wpCard.addView(liveBtn);
        root.addView(wpCard);

        scroll.addView(root);
        setContentView(scroll);

        refreshTelemetry();
        handleIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntent(intent);
    }

    private void handleIntent(Intent intent) {
        if (intent == null) return;
        if (intent.getBooleanExtra("set_live", false)) {
            launchLiveWallpaperPicker();
        }
    }

    private LinearLayout makeCard(String titleText) {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(36, 32, 36, 32);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.WHITE);
        bg.setCornerRadius(32f);
        bg.setStroke(2, Color.rgb(229, 229, 234));
        card.setBackground(bg);

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, 28);
        card.setLayoutParams(lp);

        TextView title = new TextView(this);
        title.setText(titleText);
        title.setTextColor(Color.rgb(29, 29, 31));
        title.setTextSize(17f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setPadding(0, 0, 0, 14);
        card.addView(title);
        return card;
    }

    private Button makeButton(String label, boolean primary) {
        Button btn = new Button(this);
        btn.setText(label);
        btn.setAllCaps(false);
        GradientDrawable bg = new GradientDrawable();
        bg.setCornerRadius(999f);
        if (primary) {
            bg.setColor(Color.rgb(0, 113, 227));
            btn.setTextColor(Color.WHITE);
        } else {
            bg.setColor(Color.rgb(242, 242, 247));
            btn.setTextColor(Color.rgb(29, 29, 31));
        }
        btn.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 16, 0, 0);
        btn.setLayoutParams(lp);
        return btn;
    }

    private void refreshTelemetry() {
        Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        int level = bat != null ? bat.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) : -1;
        int tempTenths = bat != null ? bat.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) : 0;

        StatFs stat = new StatFs(Environment.getDataDirectory().getPath());
        double availGb = (stat.getAvailableBytes() / (1024.0 * 1024.0 * 1024.0));
        double totalGb = (stat.getTotalBytes() / (1024.0 * 1024.0 * 1024.0));

        telemetryText.setText(String.format(
                "Battery: %d%% (%.1f°C)\nStorage: %.1f GB free / %.1f GB total\nABI: %s",
                level, tempTenths / 10.0, availGb, totalGb, Build.SUPPORTED_ABIS[0]));

        boolean igSuspended = false;
        try {
            igSuspended = getPackageManager().isPackageSuspended("com.instagram.android");
        } catch (PackageManager.NameNotFoundException ignored) {
        } catch (Exception ignored) {
        }
        focusStatusText.setText(igSuspended
                ? "Instagram (com.instagram.android): SUSPENDED by UADA"
                : "Instagram (com.instagram.android): Active (within limit)");
    }

    private void sendHeartbeat() {
        final String base = serverUrlInput.getText().toString().trim().replaceAll("/+$", "");
        syncStatusText.setText("Connecting to " + base + "...");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
                    int level = bat != null ? bat.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) : -1;
                    URL url = new URL(base + "/api/companion/heartbeat");
                    HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(5000);
                    conn.setReadTimeout(5000);
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json");
                    String body = "{\"device_id\":\"android_01\",\"app_version\":\"0.1.0\",\"battery_percent\":" + level + "}";
                    try (OutputStream os = conn.getOutputStream()) {
                        os.write(body.getBytes(StandardCharsets.UTF_8));
                    }
                    int code = conn.getResponseCode();
                    BufferedReader br = new BufferedReader(new InputStreamReader(
                            code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream(),
                            StandardCharsets.UTF_8));
                    final String resp = br.readLine();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            syncStatusText.setText("Heartbeat OK (" + code + "): " + resp);
                            Toast.makeText(MainActivity.this, "Synced with UADA", Toast.LENGTH_SHORT).show();
                        }
                    });
                } catch (final Exception e) {
                    Log.e(TAG, "Heartbeat failed", e);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            syncStatusText.setText("Sync failed: " + e.getMessage());
                        }
                    });
                }
            }
        }).start();
    }

    private void fetchRemoteGet(final String path) {
        final String base = serverUrlInput.getText().toString().trim().replaceAll("/+$", "");
        remoteOutputText.setText("Requesting " + path + "...");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    HttpURLConnection conn = (HttpURLConnection) new URL(base + path).openConnection();
                    conn.setRequestMethod("GET");
                    conn.setConnectTimeout(6000);
                    conn.setReadTimeout(15000);
                    int code = conn.getResponseCode();
                    BufferedReader br = new BufferedReader(new InputStreamReader(
                            code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream(),
                            StandardCharsets.UTF_8));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line).append("\n");
                    final String out = sb.toString();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            remoteOutputText.setText("HTTP " + code + ":\n" + out.substring(0, Math.min(out.length(), 1400)));
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            remoteOutputText.setText("Failed: " + e.getMessage());
                        }
                    });
                }
            }
        }).start();
    }

    private void runRemoteAsk(final String prompt) {
        final String base = serverUrlInput.getText().toString().trim().replaceAll("/+$", "");
        remoteOutputText.setText("Running AI command...");
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    HttpURLConnection conn = (HttpURLConnection) new URL(base + "/api/ask").openConnection();
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(6000);
                    conn.setReadTimeout(20000);
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json");
                    String escaped = prompt.replace("\\", "\\\\").replace("\"", "\\\"");
                    String body = "{\"request\":\"" + escaped + "\",\"approved\":true}";
                    try (OutputStream os = conn.getOutputStream()) {
                        os.write(body.getBytes(StandardCharsets.UTF_8));
                    }
                    int code = conn.getResponseCode();
                    BufferedReader br = new BufferedReader(new InputStreamReader(
                            code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream(),
                            StandardCharsets.UTF_8));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line).append("\n");
                    final String out = sb.toString();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            remoteOutputText.setText("HTTP " + code + ":\n" + out.substring(0, Math.min(out.length(), 1400)));
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            remoteOutputText.setText("Failed: " + e.getMessage());
                        }
                    });
                }
            }
        }).start();
    }

    private void launchLiveWallpaperPicker() {
        Intent intent = new Intent(WallpaperManager.ACTION_CHANGE_LIVE_WALLPAPER);
        intent.putExtra(
                WallpaperManager.EXTRA_LIVE_WALLPAPER_COMPONENT,
                new ComponentName(this, UadaLiveWallpaperService.class));
        startActivity(intent);
    }
}
