package com.vechat.app;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.app.AlertDialog;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * 单 Activity 版界面：昵称 + 在线列表 + 手动连接 + 会话。
 *
 * <p>手动连接是刻意加的兜底：广播被路由器 AP 隔离掐掉时，自动发现就是通不了，
 * 这种网络下只能靠 IP 直连。
 */
public class MainActivity extends Activity implements Engine.Listener {

    private static final int REQ_FILE = 1001;
    private static final int REQ_NOTIFY = 1002;
    private static final String PREF = "vechat";
    private static final String KEY_NICK = "nickname";
    private static final String KEY_LAST_IP = "last_ip";
    private static final String KEY_LAST_PORT = "last_port";

    private EditText nickInput;
    private Button toggleBtn;
    private Button rescanBtn;
    private TextView statusView;
    private TextView diagView;
    private LinearLayout peerBox;
    private ScrollView peerScroll;
    private TextView peersTitle;
    private Button listToggleBtn;
    private CheckBox autoBox;
    private boolean listOpen = true;
    private TextView chatLog;
    private ScrollView chatScroll;
    private EditText manualIp;
    private EditText manualPort;
    private Button manualBtn;
    private EditText messageInput;
    private Button sendBtn;
    private Button fileBtn;

    private final List<Engine.Peer> peers = new ArrayList<>();
    private static final String KEY_LAST_NICK = "last_nick";
    private static final String KEY_AUTO = "auto_discovery";
    private static final String KEY_LIST_OPEN = "list_open";
    private String selectedNodeId;
    private String lastSavedPath;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(buildUi());
        Engine.get().addListener(this);
        requestNotificationPermission();
        refreshToggle();
        renderPeers();
    }

    @Override
    protected void onDestroy() {
        Engine.get().removeListener(this);
        super.onDestroy();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshToggle();
        renderPeers();
    }

    // ---------- UI ----------

    private View buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(12);
        root.setPadding(pad, dp(6), pad, dp(6));

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);

        nickInput = new EditText(this);
        nickInput.setHint("昵称");
        nickInput.setSingleLine(true);
        nickInput.setInputType(InputType.TYPE_CLASS_TEXT);
        nickInput.setText(getPrefs().getString(KEY_NICK, "user"));
        top.addView(nickInput, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        toggleBtn = new Button(this);
        toggleBtn.setText("上线");
        toggleBtn.setOnClickListener(v -> toggleOnline());
        top.addView(toggleBtn);

        rescanBtn = new Button(this);
        rescanBtn.setText("扫描");
        rescanBtn.setEnabled(false);
        rescanBtn.setOnClickListener(v -> {
            Engine.get().rescan();
            Engine.get().scanSubnet();
        });
        top.addView(rescanBtn);

        root.addView(top);

        statusView = new TextView(this);
        statusView.setTextSize(12f);
        statusView.setTextColor(0xFF444444);
        statusView.setText("未上线");
        root.addView(statusView);

        diagView = new TextView(this);
        diagView.setTextSize(11f);
        diagView.setTextColor(0xFF888888);
        root.addView(diagView);

        LinearLayout tools = new LinearLayout(this);
        tools.setOrientation(LinearLayout.HORIZONTAL);
        tools.setGravity(Gravity.CENTER_VERTICAL);

        autoBox = new CheckBox(this);
        autoBox.setText("自动发现");
        autoBox.setTextSize(12f);
        autoBox.setChecked(getPrefs().getBoolean(KEY_AUTO, true));
        autoBox.setOnCheckedChangeListener((b, checked) -> {
            getPrefs().edit().putBoolean(KEY_AUTO, checked).apply();
            Engine.get().setAutoDiscovery(checked);
            appendLine(checked ? "自动发现已开启（每 3 秒广播一次）"
                    : "自动发现已关闭（不再外发广播，只能收别人的）");
        });
        tools.addView(autoBox, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        listToggleBtn = new Button(this);
        listToggleBtn.setTextSize(12f);
        listToggleBtn.setAllCaps(false);
        listToggleBtn.setOnClickListener(v -> {
            listOpen = !listOpen;
            getPrefs().edit().putBoolean(KEY_LIST_OPEN, listOpen).apply();
            applyListState();
        });
        tools.addView(listToggleBtn);
        root.addView(tools);

        peersTitle = new TextView(this);
        peersTitle.setText("设备与好友");
        peersTitle.setTextSize(13f);
        peersTitle.setTypeface(Typeface.DEFAULT_BOLD);
        peersTitle.setPadding(0, dp(6), 0, dp(2));
        root.addView(peersTitle);

        // 用一排真正的按钮而不是 ListView 的裸文字：之前那行"111 10.22.x.x:5000"
        // 看着像状态文字，用户根本不知道能点。
        peerScroll = new ScrollView(this);
        peerBox = new LinearLayout(this);
        peerBox.setOrientation(LinearLayout.VERTICAL);
        peerScroll.addView(peerBox);
        root.addView(peerScroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(150)));

        listOpen = getPrefs().getBoolean(KEY_LIST_OPEN, true);
        applyListState();

        LinearLayout manual = new LinearLayout(this);
        manual.setOrientation(LinearLayout.HORIZONTAL);
        manual.setGravity(Gravity.CENTER_VERTICAL);
        manual.setPadding(0, dp(2), 0, dp(2));

        manualIp = new EditText(this);
        manualIp.setHint("对方 IP");
        manualIp.setSingleLine(true);
        manualIp.setInputType(InputType.TYPE_CLASS_TEXT);
        manualIp.setText(getPrefs().getString(KEY_LAST_IP, ""));
        manual.addView(manualIp, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        manualPort = new EditText(this);
        manualPort.setSingleLine(true);
        manualPort.setInputType(InputType.TYPE_CLASS_NUMBER);
        manualPort.setText(getPrefs().getString(KEY_LAST_PORT, "5000"));
        manual.addView(manualPort, new LinearLayout.LayoutParams(dp(64),
                ViewGroup.LayoutParams.WRAP_CONTENT));

        manualBtn = new Button(this);
        manualBtn.setText("连接");
        manualBtn.setEnabled(false);
        manualBtn.setOnClickListener(v -> manualConnect());
        manual.addView(manualBtn);
        root.addView(manual);

        chatScroll = new ScrollView(this);
        chatScroll.setBackgroundColor(0xFFF6F6F6);
        chatLog = new TextView(this);
        chatLog.setTextSize(13f);
        chatLog.setPadding(dp(8), dp(6), dp(8), dp(6));
        chatLog.setTextIsSelectable(true);
        chatScroll.addView(chatLog);
        root.addView(chatScroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout bottom = new LinearLayout(this);
        bottom.setOrientation(LinearLayout.HORIZONTAL);
        bottom.setGravity(Gravity.CENTER_VERTICAL);

        messageInput = new EditText(this);
        messageInput.setHint("输入消息");
        messageInput.setSingleLine(true);
        bottom.addView(messageInput, new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        sendBtn = new Button(this);
        sendBtn.setText("发送");
        sendBtn.setEnabled(false);
        sendBtn.setOnClickListener(v -> sendMessage());
        bottom.addView(sendBtn);

        fileBtn = new Button(this);
        fileBtn.setText("文件");
        fileBtn.setEnabled(false);
        fileBtn.setOnClickListener(v -> pickFile());
        bottom.addView(fileBtn);

        root.addView(bottom);
        return root;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }

    // ---------- 上线 / 下线 ----------

    private SharedPreferences getPrefs() {
        return getSharedPreferences(PREF, MODE_PRIVATE);
    }

    private void toggleOnline() {
        Engine engine = Engine.get();
        if (engine.isRunning()) {
            startService(new Intent(this, VeChatService.class)
                    .setAction(VeChatService.ACTION_STOP));
            statusView.setText("已下线");
        } else {
            String nick = nickInput.getText().toString().trim();
            if (nick.isEmpty()) {
                toast("先填昵称");
                return;
            }
            getPrefs().edit().putString(KEY_NICK, nick).apply();
            startService(new Intent(this, VeChatService.class)
                    .setAction(VeChatService.ACTION_START)
                    .putExtra(VeChatService.EXTRA_NICKNAME, nick)
                    .putExtra(VeChatService.EXTRA_AUTO_DISCOVERY, autoBox.isChecked()));
            statusView.setText("正在上线…");
        }
        refreshToggle();
    }

    private void refreshToggle() {
        Engine eng = Engine.get();
        boolean on = eng.isRunning();
        toggleBtn.setText(on ? "下线" : "上线");
        nickInput.setEnabled(!on);
        rescanBtn.setEnabled(on);
        manualBtn.setEnabled(on);
        if (on) {
            String fp = fingerprintText(eng);
            statusView.setText("在线 · TCP " + eng.getTcpPort() + " · 指纹 " + fp);
            int udpPort = eng.getDiscoveryPort();
            int got = eng.getDiscoveryReceived();
            String nodeId = eng.getIdentity() == null ? "?" : eng.getIdentity().nodeId;
            if (nodeId.length() > 8) nodeId = nodeId.substring(0, 8);
            int other = eng.getDiscoveryPeerPackets();
            diagView.setText("节点 " + nodeId
                    + " · UDP " + (udpPort > 0 ? String.valueOf(udpPort) : "失败")
                    + " · 收广播 " + got + " 包（他人 " + other + "）"
                    + (other == 0 && udpPort > 0
                    ? "（他人的一包都没收到，多半跨了子网或被 AP 隔离）" : ""));
        } else {
            diagView.setText("");
        }
    }

    private String fingerprintText(Engine engine) {
        try {
            return Crypto.fingerprint(engine.getIdentity().publicKeyB64);
        } catch (Exception e) {
            return "?";
        }
    }

    // ---------- 列表 ----------

    private void applyListState() {
        if (peerScroll == null || listToggleBtn == null) return;
        peerScroll.setVisibility(listOpen ? View.VISIBLE : View.GONE);
        listToggleBtn.setText(listOpen ? "收起" : "展开");
    }

    private void renderPeers() {
        Engine eng = Engine.get();
        peers.clear();
        peers.addAll(eng.snapshotPeers());
        peerBox.removeAllViews();

        List<TrustedStore.Contact> contacts = TrustedStore.load(this);
        java.util.Set<String> liveIds = new java.util.HashSet<>();
        for (Engine.Peer p : peers) liveIds.add(p.nodeId);

        // 1) 实时会话/刚发现的：状态 + 一键连接
        for (Engine.Peer p : peers) {
            boolean ready = p.session != null && p.session.isReady();
            String fp = (ready && p.session.getFingerprint() != null
                    && !p.session.getFingerprint().isEmpty())
                    ? " · 指纹 " + p.session.getFingerprint() : "";
            String state = ready ? "已连接 · 点我发消息"
                    : (p.isOnline() ? "未连接 · 点我连接" : "已离线 · 点我重连");
            Button b = peerButton(p.displayName() + "\n" + p.ip + ":" + p.tcpPort
                    + "  " + state + fp);
            b.setOnClickListener(v -> onPeerTapped(p));
            if (liveIds.contains(p.nodeId)) attachLongPressDelete(b, p.nodeId, p.displayName());
            peerBox.addView(b);
        }

        // 2) 通讯录里当前不在线的：点一下直连，长按删除
        int extra = 0;
        for (TrustedStore.Contact ct : contacts) {
            if (liveIds.contains(ct.nodeId)) continue;
            extra++;
            Button b = peerButton(ct.displayName() + "\n" + ct.ip + ":" + ct.port
                    + "  通讯录 · 点我重连");
            b.setOnClickListener(v -> {
                manualIp.setText(ct.ip);
                manualPort.setText(String.valueOf(ct.port));
                Engine.get().connectManual(ct.ip, ct.port);
            });
            attachLongPressDelete(b, ct.nodeId, ct.displayName());
            peerBox.addView(b);
        }

        if (peers.isEmpty() && extra == 0) {
            TextView hint = new TextView(this);
            hint.setText("还没有设备。点「扫描」主动找，或在下面填 IP 直连；握过手的人会自动进通讯录。");
            hint.setTextSize(12f);
            hint.setTextColor(0xFF888888);
            hint.setPadding(dp(4), dp(4), dp(4), dp(4));
            peerBox.addView(hint);
        }

        peersTitle.setText("设备与好友（" + (peers.size() + extra) + "）"
                + (extra > 0 ? "  在线 " + peers.size() : ""));

        boolean connected = false;
        if (selectedNodeId != null) {
            for (Engine.Peer p : peers) {
                if (p.nodeId.equals(selectedNodeId) && p.session != null && p.session.isReady()) {
                    connected = true;
                    break;
                }
            }
        }
        // 对方主动拨进来时用户从没点过列表，这里自动选中唯一就绪的会话，
        // 否则"发送"一直是灰的，按下去当然没反应。
        if (!connected) {
            for (Engine.Peer p : peers) {
                if (p.session != null && p.session.isReady()) {
                    selectedNodeId = p.nodeId;
                    connected = true;
                    appendLine("已自动选中 " + p.displayName());
                    break;
                }
            }
        }
        sendBtn.setEnabled(connected);
        fileBtn.setEnabled(connected);

        if (peers.size() == 1 && manualIp.getText().toString().trim().isEmpty()) {
            manualIp.setText(peers.get(0).ip);
            manualPort.setText(String.valueOf(peers.get(0).tcpPort));
        }
    }

    private void attachLongPressDelete(Button b, String nodeId, String name) {
        if (!TrustedStore.has(this, nodeId)) return;
        b.setOnLongClickListener(v -> {
            new AlertDialog.Builder(this)
                    .setTitle("从通讯录移除")
                    .setMessage("把 " + name + " 从通讯录删掉？只是本地记录，不影响正在连的会话。")
                    .setPositiveButton("删除", (d, w) -> {
                        TrustedStore.remove(this, nodeId);
                        appendLine("已从通讯录移除 " + name);
                        renderPeers();
                    })
                    .setNegativeButton("取消", null)
                    .show();
            return true;
        });
    }

    private Button peerButton(String text) {
        Button b = new Button(this);
        b.setAllCaps(false);
        b.setTextSize(13f);
        b.setText(text);
        b.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        b.setBackgroundColor(0xFFEDEDED);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, dp(2), 0, dp(2));
        b.setLayoutParams(lp);
        return b;
    }

    private void onPeerTapped(Engine.Peer peer) {
        selectedNodeId = peer.nodeId;
        if (peer.session != null && peer.session.isReady()) {
            appendLine("— 已选择 " + peer.displayName() + " —");
            sendBtn.setEnabled(true);
            fileBtn.setEnabled(true);
            toast("已选中 " + peer.displayName());
            return;
        }
        appendLine("正在拨号 " + peer.ip + ":" + peer.tcpPort + " …");
        Engine.get().connect(peer);
    }

    private void manualConnect() {
        String ip = manualIp.getText().toString().trim();
        String portText = manualPort.getText().toString().trim();
        int port;
        try {
            port = Integer.parseInt(portText);
        } catch (NumberFormatException e) {
            toast("端口不合法");
            return;
        }
        if (ip.isEmpty() || port <= 0 || port > 65535) {
            toast("IP / 端口不合法");
            return;
        }
        getPrefs().edit().putString(KEY_LAST_IP, ip)
                .putString(KEY_LAST_PORT, String.valueOf(port)).apply();
        Engine.get().connectManual(ip, port);
    }

    // ---------- 消息 ----------

    private Engine.Peer currentPeer() {
        if (selectedNodeId == null) return null;
        return Engine.get().findByNodeId(selectedNodeId);
    }

    private void sendMessage() {
        String text = messageInput.getText().toString().trim();
        if (text.isEmpty()) {
            toast("消息是空的");
            return;
        }
        Engine.Peer peer = currentPeer();
        if (peer == null || peer.session == null || !peer.session.isReady()) {
            toast("还没有可用会话，先在列表里点一下对方");
            return;
        }
        final Session session = peer.session;
        final String payload = text;
        messageInput.setText("");
        // 必须离开主线程再动 socket：主线程写 socket 会被系统直接拦掉
        // （NetworkOnMainThreadException），而文件是后台线程发的所以一直正常。
        new Thread(() -> {
            final boolean ok = Engine.get().sendChat(peer, payload);
            if (ok) return;
            final String why = session.getLastSendError();
            runOnUiThread(() -> {
                messageInput.setText(payload);
                appendLine("✗ 发送失败：" + (why.isEmpty() ? "未知原因" : why));
                toast("发送失败：" + (why.isEmpty() ? "未知原因" : why));
            });
        }, "vechat-chat-send").start();
    }

    private void pickFile() {
        if (currentPeer() == null) {
            toast("先选一个联系人");
            return;
        }
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(intent, REQ_FILE);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_FILE && resultCode == RESULT_OK && data != null
                && data.getData() != null) {
            File local = copyToCache(data.getData());
            Engine.Peer peer = currentPeer();
            if (local != null && peer != null) Engine.get().sendFile(peer, local);
        }
    }

    /** SAF 的 content:// 不能直接当 File 用，先复制到 cache 再发。 */
    private File copyToCache(Uri uri) {
        try {
            String name = Protocol.sanitizeFilename(queryName(uri));
            File out = new File(getCacheDir(), name);
            try (InputStream in = getContentResolver().openInputStream(uri);
                 OutputStream os = new FileOutputStream(out)) {
                if (in == null) return null;
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
            }
            return out;
        } catch (Exception e) {
            toast("读取文件失败: " + e.getMessage());
            return null;
        }
    }

    private String queryName(Uri uri) {
        try (android.database.Cursor c = getContentResolver().query(uri, null, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) {
                    String n = c.getString(idx);
                    if (n != null && !n.isEmpty()) return n;
                }
            }
        } catch (Exception ignored) {
        }
        String last = uri.getLastPathSegment();
        return last == null ? "file" : last;
    }

    private void appendLine(String line) {
        String stamp = new SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(new Date());
        chatLog.append(stamp + "  " + line + "\n");
        chatScroll.post(() -> chatScroll.fullScroll(View.FOCUS_DOWN));
    }

    private void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
    }

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFY);
        }
        // API 26–28 写公共"下载"目录要存储权限；29 起走 MediaStore 不需要
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE}, 1003);
        }
    }

    // ---------- Engine 回调（网络线程，必须切主线程） ----------

    @Override
    public void onPeersChanged() {
        runOnUiThread(() -> {
            renderPeers();
            refreshToggle();
        });
    }

    @Override
    public void onChat(Engine.Peer peer, String text, boolean outgoing, double ts) {
        runOnUiThread(() -> appendLine((outgoing ? "我 → " : "")
                + ((peer == null) ? "?" : peer.displayName())
                + (outgoing ? "" : " → 我") + "：" + text));
    }

    @Override
    public void onSessionReady(Engine.Peer peer) {
        runOnUiThread(() -> {
            appendLine("✓ 与 " + (peer == null ? "对端" : peer.displayName()) + " 完成握手");
            if (peer != null) {
                selectedNodeId = peer.nodeId;
                getPrefs().edit().putString(KEY_LAST_IP, peer.ip)
                        .putString(KEY_LAST_PORT, String.valueOf(peer.tcpPort))
                        .putString(KEY_LAST_NICK, peer.nickname).apply();
                // 握过手就进通讯录，下次不用等发现
                TrustedStore.upsert(this, peer.nodeId, peer.nickname, peer.ip, peer.tcpPort);
            }
            renderPeers();
            refreshToggle();
        });
    }

    @Override
    public void onSessionClosed(Engine.Peer peer, String reason) {
        runOnUiThread(() -> {
            appendLine("✗ 会话断开：" + reason);
            renderPeers();
        });
    }

    @Override
    public void onFileProgress(Engine.Peer peer, String name, long received, long total) {
        final long percent = total <= 0 ? 0L : (received * 100L) / total;
        runOnUiThread(() -> diagView.setText(String.format(Locale.getDefault(),
                "%s  %d%%", name, percent)));
    }

    @Override
    public void onFileDone(Engine.Peer peer, String name, String path, boolean ok, String error) {
        runOnUiThread(() -> {
            if (ok) {
                appendLine("✓ 收到文件 " + name + " → " + path);
                toast("已保存到 " + path);
                lastSavedPath = path;
            } else {
                appendLine("✗ 文件 " + name + " 失败：" + error);
            }
            refreshToggle();
        });
    }

    /** 只写日志、不覆盖状态栏——之前状态栏被 refreshToggle 冲掉，错误全看不见。 */
    @Override
    public void onNotice(String message) {
        runOnUiThread(() -> {
            appendLine(message);
            refreshToggle();
        });
    }
}
