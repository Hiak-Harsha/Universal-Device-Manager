package com.uada.companion;

import android.app.Activity;
import android.app.WallpaperManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.res.AssetFileDescriptor;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.media.MediaMetadataRetriever;
import android.os.Bundle;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;

public class MainActivity extends Activity {
    private TextView statusText;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setBackgroundColor(Color.rgb(15, 23, 42));
        root.setPadding(64, 64, 64, 64);

        TextView title = new TextView(this);
        title.setText("UADA Companion");
        title.setTextColor(Color.WHITE);
        title.setTextSize(24f);
        title.setGravity(Gravity.CENTER);

        statusText = new TextView(this);
        statusText.setText("Ready: Home live wallpaper pauses when screen is off or in apps.");
        statusText.setTextColor(Color.rgb(148, 163, 184));
        statusText.setTextSize(14f);
        statusText.setGravity(Gravity.CENTER);
        statusText.setPadding(0, 24, 0, 40);

        Button liveBtn = new Button(this);
        liveBtn.setText("Set Home Live Wallpaper");
        liveBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                launchLiveWallpaperPicker();
            }
        });

        Button lockBtn = new Button(this);
        lockBtn.setText("Apply Lock Screen Frame");
        lockBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                applyLockScreenFromVideo();
            }
        });

        root.addView(title);
        root.addView(statusText);
        root.addView(liveBtn);
        root.addView(lockBtn);
        setContentView(root);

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
        if (intent.getBooleanExtra("apply_lock", false)) {
            applyLockScreenFromVideo();
        }
        if (intent.getBooleanExtra("set_live", false)) {
            launchLiveWallpaperPicker();
        }
    }

    private void applyLockScreenFromVideo() {
        MediaMetadataRetriever retriever = new MediaMetadataRetriever();
        try {
            AssetFileDescriptor afd = getResources().openRawResourceFd(R.raw.lock_wallpaper);
            retriever.setDataSource(afd.getFileDescriptor(), afd.getStartOffset(), afd.getLength());
            afd.close();
            Bitmap frame = retriever.getFrameAtTime(1_000_000L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC);
            if (frame == null) {
                frame = retriever.getFrameAtTime(0L);
            }
            if (frame != null) {
                WallpaperManager wm = WallpaperManager.getInstance(this);
                wm.setBitmap(frame, null, true, WallpaperManager.FLAG_LOCK);
                Log.i("UadaCompanion", "Lock screen updated via FLAG_LOCK");
                statusText.setText("Lock screen updated (static frame, 0% battery overhead).");
                Toast.makeText(this, "Lock screen wallpaper updated!", Toast.LENGTH_SHORT).show();
            }
        } catch (Exception e) {
            Log.e("UadaCompanion", "Lock screen update failed", e);
            statusText.setText("Lock screen update failed: " + e.getMessage());
        } finally {
            try {
                retriever.release();
            } catch (Exception ignored) {
            }
        }
    }

    private void launchLiveWallpaperPicker() {
        Intent intent = new Intent(WallpaperManager.ACTION_CHANGE_LIVE_WALLPAPER);
        intent.putExtra(
                WallpaperManager.EXTRA_LIVE_WALLPAPER_COMPONENT,
                new ComponentName(this, UadaLiveWallpaperService.class));
        startActivity(intent);
    }
}
