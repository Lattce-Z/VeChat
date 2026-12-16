package com.vechat.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;

/**
 * 前台服务：Android 10+ 后台进程会被冻结，靠 startForeground 把进程升级成"可见"，
 * 否则锁屏几分钟后 UDP 广播和 TCP 监听都会被系统掐掉。
 */
public class VeChatService extends Service {

    public static final String ACTION_START = "com.vechat.app.START";
    public static final String ACTION_STOP = "com.vechat.app.STOP";
    public static final String EXTRA_NICKNAME = "nickname";
    public static final String EXTRA_AUTO_DISCOVERY = "auto_discovery";

    private static final String CHANNEL_ID = "vechat-online";
    private static final int NOTIFICATION_ID = 1001;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? null : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            Engine.get().stop();
            stopForeground(true);
            stopSelf();
            return START_NOT_STICKY;
        }

        String nickname = intent == null ? null : intent.getStringExtra(EXTRA_NICKNAME);
        createChannel();
        startForeground(NOTIFICATION_ID, buildNotification());
        boolean auto = intent == null || intent.getBooleanExtra(EXTRA_AUTO_DISCOVERY, true);
        Engine.get().start(this, nickname, auto);
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onDestroy() {
        Engine.get().stop();
        super.onDestroy();
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "VeChat 在线", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("保持局域网发现与会话存活");
        nm.createNotificationChannel(channel);
    }

    private Notification buildNotification() {
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        return builder
                .setContentTitle("VeChat 在线")
                .setContentText("正在监听局域网会话")
                .setSmallIcon(R.drawable.ic_launcher)
                .setOngoing(true)
                .build();
    }
}
