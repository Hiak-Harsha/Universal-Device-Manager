package com.uada.companion;

import android.app.KeyguardManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.res.AssetFileDescriptor;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Shader;
import android.media.MediaPlayer;
import android.service.wallpaper.WallpaperService;
import android.util.Log;
import android.view.SurfaceHolder;

public class UadaLiveWallpaperService extends WallpaperService {
    private static final String TAG = "UadaCompanion";

    @Override
    public Engine onCreateEngine() {
        return new DualCarVideoEngine();
    }

    private class DualCarVideoEngine extends Engine {
        private MediaPlayer mediaPlayer = null;
        private boolean prepared = false;
        private boolean visible = false;
        private int currentRawResId = 0;

        private final BroadcastReceiver unlockReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                if (!visible) return;
                int desired = pickDesiredVideoRes();
                if (desired != currentRawResId) {
                    loadAndPlay(getSurfaceHolder(), desired);
                }
            }
        };

        private int pickDesiredVideoRes() {
            KeyguardManager km = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
            boolean locked = (km != null && km.isKeyguardLocked());
            return locked ? R.raw.lock_wallpaper : R.raw.wallpaper;
        }

        private void loadAndPlay(SurfaceHolder holder, int rawResId) {
            if (holder == null || !holder.getSurface().isValid()) return;
            releasePlayer();
            currentRawResId = rawResId;
            try {
                Log.i(TAG, "Loading video res=" + (rawResId == R.raw.lock_wallpaper ? "lock_wallpaper" : "home_wallpaper"));
                prepared = false;
                MediaPlayer mp = new MediaPlayer();
                AssetFileDescriptor afd = getResources().openRawResourceFd(rawResId);
                if (afd == null) {
                    drawFallback(holder);
                    return;
                }
                mp.setDataSource(afd.getFileDescriptor(), afd.getStartOffset(), afd.getLength());
                afd.close();
                mp.setSurface(holder.getSurface());
                mp.setLooping(true);
                mp.setVolume(0f, 0f);
                mp.setVideoScalingMode(MediaPlayer.VIDEO_SCALING_MODE_SCALE_TO_FIT_WITH_CROPPING);
                mp.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                    @Override
                    public void onPrepared(MediaPlayer player) {
                        prepared = true;
                        Log.i(TAG, "MediaPlayer prepared; visible=" + visible);
                        if (visible) {
                            player.start();
                        }
                    }
                });
                mp.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                    @Override
                    public boolean onError(MediaPlayer mp, int what, int extra) {
                        Log.e(TAG, "MediaPlayer error what=" + what + " extra=" + extra);
                        releasePlayer();
                        drawFallback(holder);
                        return true;
                    }
                });
                mp.prepareAsync();
                mediaPlayer = mp;
            } catch (Exception e) {
                Log.e(TAG, "Failed to init MediaPlayer", e);
                releasePlayer();
                drawFallback(holder);
            }
        }

        private void releasePlayer() {
            prepared = false;
            if (mediaPlayer != null) {
                try {
                    if (mediaPlayer.isPlaying()) {
                        mediaPlayer.stop();
                    }
                } catch (Exception ignored) {
                }
                try {
                    mediaPlayer.release();
                } catch (Exception ignored) {
                }
                mediaPlayer = null;
            }
        }

        private void drawFallback(SurfaceHolder holder) {
            Canvas canvas = null;
            try {
                canvas = holder.lockCanvas();
                if (canvas == null) return;
                Paint p = new Paint();
                p.setShader(new LinearGradient(
                        0, 0, canvas.getWidth(), canvas.getHeight(),
                        Color.rgb(10, 15, 36), Color.rgb(18, 28, 62), Shader.TileMode.CLAMP));
                canvas.drawRect(0, 0, canvas.getWidth(), canvas.getHeight(), p);
            } finally {
                if (canvas != null) {
                    holder.unlockCanvasAndPost(canvas);
                }
            }
        }

        @Override
        public void onCreate(SurfaceHolder surfaceHolder) {
            super.onCreate(surfaceHolder);
            IntentFilter filter = new IntentFilter();
            filter.addAction(Intent.ACTION_USER_PRESENT);
            filter.addAction(Intent.ACTION_SCREEN_ON);
            registerReceiver(unlockReceiver, filter, Context.RECEIVER_NOT_EXPORTED);
        }

        @Override
        public void onDestroy() {
            try {
                unregisterReceiver(unlockReceiver);
            } catch (Exception ignored) {
            }
            releasePlayer();
            super.onDestroy();
        }

        @Override
        public void onSurfaceCreated(SurfaceHolder holder) {
            super.onSurfaceCreated(holder);
            loadAndPlay(holder, pickDesiredVideoRes());
        }

        @Override
        public void onSurfaceChanged(SurfaceHolder holder, int format, int width, int height) {
            super.onSurfaceChanged(holder, format, width, height);
            if (mediaPlayer != null && holder.getSurface().isValid()) {
                mediaPlayer.setSurface(holder.getSurface());
            }
        }

        @Override
        public void onVisibilityChanged(boolean visible) {
            this.visible = visible;
            if (visible) {
                int desired = pickDesiredVideoRes();
                if (mediaPlayer == null || desired != currentRawResId) {
                    loadAndPlay(getSurfaceHolder(), desired);
                } else if (prepared) {
                    try {
                        mediaPlayer.start();
                    } catch (Exception e) {
                        Log.e(TAG, "start() failed", e);
                    }
                }
            } else if (mediaPlayer != null && prepared) {
                try {
                    if (mediaPlayer.isPlaying()) {
                        mediaPlayer.pause();
                    }
                } catch (Exception ignored) {
                }
            }
        }

        @Override
        public void onSurfaceDestroyed(SurfaceHolder holder) {
            super.onSurfaceDestroyed(holder);
            visible = false;
            releasePlayer();
        }
    }
}
