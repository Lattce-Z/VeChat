package com.vechat.app;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.IOException;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 把发现、监听、会话三块拼起来的最小引擎（对应桌面端 peer_manager.py 的职责）。
 *
 * <p>只有一条铁律：所有回调都在网络线程里跑，UI 层收到事件后必须自己切回主线程。
 */
public final class Engine implements UdpDiscovery.Listener, Session.Listener {

    private static final String TAG = "VeChat.Engine";
    private static volatile Engine instance;

    public static Engine get() {
        Engine local = instance;
        if (local == null) {
            synchronized (Engine.class) {
                if (instance == null) instance = new Engine();
                local = instance;
            }
        }
        return local;
    }

    public interface Listener {
        void onPeersChanged();

        void onChat(Peer peer, String text, boolean outgoing, double ts);

        void onSessionReady(Peer peer);

        void onSessionClosed(Peer peer, String reason);

        void onFileProgress(Peer peer, String name, long received, long total);

        void onFileDone(Peer peer, String name, String path, boolean ok, String error);

        void onNotice(String message);
    }

    /** 一个局域网对端。 */
    public static final class Peer {
        public final String nodeId;
        public volatile String ip;
        public volatile String nickname;
        public volatile int tcpPort;
        public volatile long lastSeen;
        public volatile boolean online = true;
        public volatile Session session;

        Peer(String nodeId, String ip, String nickname, int tcpPort) {
            this.nodeId = nodeId;
            this.ip = ip;
            this.nickname = nickname;
            this.tcpPort = tcpPort;
            this.lastSeen = System.currentTimeMillis();
        }

        /** 广播超时不算"删除"，只标离线：列表不闪、索引不飘，也方便用户点重连。 */
        public boolean isOnline() {
            if (session != null && session.isReady()) return true;
            return online && System.currentTimeMillis() - lastSeen <= Config.DISCOVERY_TIMEOUT_MS;
        }

        public String displayName() {
            return nickname.isEmpty() ? ip : nickname;
        }
    }

    private final Map<String, Peer> peers = new LinkedHashMap<>();
    private volatile boolean scanning;
    private final Object peersLock = new Object();
    private final List<Listener> listeners = new ArrayList<>();

    private Context context;
    private Identity.Ident identity;
    private String nickname = Config.DEFAULT_NICKNAME;
    private int tcpPort;
    private File recvDir;

    private ServerSocket serverSocket;
    private Thread acceptThread;
    private UdpDiscovery discovery;
    private Thread sweeperThread;
    private volatile boolean running = false;

    private Engine() {}

    public synchronized boolean isRunning() {
        return running;
    }

    public String getNickname() {
        return nickname;
    }

    public Identity.Ident getIdentity() {
        return identity;
    }

    public int getTcpPort() {
        return tcpPort;
    }

    public File getRecvDir() {
        return recvDir;
    }

    // ---------- 启动 / 停止 ----------

    public synchronized void start(Context ctx, String nick) {
        start(ctx, nick, true);
    }

    public synchronized void start(Context ctx, String nick, boolean autoDiscover) {
        if (running) return;
        this.context = ctx.getApplicationContext();
        this.nickname = (nick == null || nick.trim().isEmpty()) ? Config.DEFAULT_NICKNAME : nick.trim();
        this.identity = Identity.load(this.context.getFilesDir(), this.nickname);
        this.recvDir = new File(this.context.getFilesDir(), Config.RECV_DIR);
        if (!recvDir.exists()) recvDir.mkdirs();

        try {
            bindServer();
        } catch (IOException e) {
            notify("监听失败: " + e.getMessage());
            return;
        }

        running = true;

        discovery = new UdpDiscovery(this.context, this.nickname, identity.nodeId, tcpPort, this);
        discovery.setAutoSendEnabled(autoDiscover);
        try {
            discovery.start();
            Log.i(TAG, "discovery on udp " + discovery.getListenPort() + ", tcp " + tcpPort);
        } catch (Exception e) {
            notify("自动发现启动失败: " + e.getMessage());
        }

        sweeperThread = new Thread(this::sweepLoop, "vechat-sweeper");
        sweeperThread.setDaemon(true);
        sweeperThread.start();

        notify("已上线，指纹 " + safeFingerprint());
    }

    public synchronized void stop() {
        if (!running) return;
        running = false;
        if (discovery != null) {
            discovery.stop();
            discovery = null;
        }
        if (serverSocket != null) {
            try {
                serverSocket.close();
            } catch (IOException ignored) {
            }
            serverSocket = null;
        }
        if (acceptThread != null) acceptThread.interrupt();
        if (sweeperThread != null) sweeperThread.interrupt();

        List<Peer> snapshot = snapshotPeers();
        for (Peer p : snapshot) {
            if (p.session != null) p.session.close("local stop");
        }
        synchronized (peersLock) {
            peers.clear();
        }
        notifyPeers();
    }

    private String safeFingerprint() {
        try {
            return Crypto.fingerprint(identity.publicKeyB64);
        } catch (Crypto.CryptoException e) {
            return "?";
        }
    }

    /**
     * 绑定 TCP 端口，占用时按桌面端策略往后顺延（span=100），
     * 安卓上 5000 一般空闲，但某些 ROM 的 VPN / 代理会占坑。
     */
    private void bindServer() throws IOException {
        IOException last = null;
        for (int p = Config.TCP_PORT; p < Config.TCP_PORT + 100 && p <= 65535; p++) {
            try {
                ServerSocket s = new ServerSocket();
                s.setReuseAddress(true);
                s.bind(new java.net.InetSocketAddress(p));
                serverSocket = s;
                tcpPort = p;
                break;
            } catch (IOException e) {
                last = e;
            }
        }
        if (serverSocket == null) {
            serverSocket = new ServerSocket(0);
            tcpPort = serverSocket.getLocalPort();
        }
        acceptThread = new Thread(this::acceptLoop, "vechat-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
        if (last != null) Log.w(TAG, "fallback port used: " + last.getMessage());
    }

    private void acceptLoop() {
        while (running && serverSocket != null && !serverSocket.isClosed()) {
            try {
                Socket socket = serverSocket.accept();
                Session session = new Session(socket, false, identity, nickname, tcpPort,
                        recvDir, this);
                attach(socket.getInetAddress().getHostAddress(), session);
                session.start();
            } catch (IOException e) {
                if (running) Log.w(TAG, "accept ended: " + e.getMessage());
                return;
            }
        }
    }

    // ---------- 发现回调 ----------

    @Override
    public void onPeerSeen(String nodeId, String ip, String peerNick, int peerTcpPort) {
        boolean changed = false;
        synchronized (peersLock) {
            Peer p = peers.get(nodeId);
            if (p == null) {
                p = new Peer(nodeId, ip, peerNick, peerTcpPort);
                peers.put(nodeId, p);
                changed = true;
            } else {
                boolean wasOffline = !p.online;
                if (!ip.equals(p.ip) || !peerNick.equals(p.nickname) || peerTcpPort != p.tcpPort) {
                    changed = true;
                }
                p.ip = ip;
                p.nickname = peerNick;
                p.tcpPort = peerTcpPort;
                p.lastSeen = System.currentTimeMillis();
                p.online = true;
                if (wasOffline) changed = true;
            }
        }
        if (changed) notifyPeers();
    }

    private void sweepLoop() {
        while (running) {
            try {
                Thread.sleep(2000);
            } catch (InterruptedException e) {
                return;
            }
            boolean changed = false;
            synchronized (peersLock) {
                Iterator<Map.Entry<String, Peer>> it = peers.entrySet().iterator();
                while (it.hasNext()) {
                    Peer p = it.next().getValue();
                    if (p.isOnline()) continue;
                    long stale = System.currentTimeMillis() - p.lastSeen;
                    if (stale > 10 * 60 * 1000L) {
                        it.remove();
                        changed = true;
                        continue;
                    }
                    if (p.online) {
                        p.online = false;   // 只是标灰，不删行
                        changed = true;
                    }
                    if (p.session != null && !p.session.isReady()) {
                        p.session.close("peer offline");
                        p.session = null;
                    }
                }
            }
            if (changed) notifyPeers();
        }
    }

    // ---------- 连接 ----------

    public Peer findByNodeId(String nodeId) {
        synchronized (peersLock) {
            return peers.get(nodeId);
        }
    }

    public void connect(Peer peer) {
        if (peer == null || peer.session != null && peer.session.isReady()) return;
        new Thread(() -> {
            try {
                Socket socket = new Socket();
                socket.connect(new java.net.InetSocketAddress(peer.ip, peer.tcpPort), 3000);
                Session session = new Session(socket, true, identity, nickname, tcpPort,
                        recvDir, this);
                peer.session = session;
                session.start();
            } catch (IOException e) {
                notify("连接 " + peer.ip + " 失败: " + e.getMessage());
            }
        }, "vechat-dial").start();
    }

    /** 手动连接：完全绕过广播发现，直接 dial IP:port。广播被路由器掐了也能用。 */
    public void connectManual(String host, int port) {
        if (host == null || host.trim().isEmpty()) {
            notify("先填对方 IP");
            return;
        }
        String h = host.trim();
        notify("拨号 " + h + ":" + port + " …");
        new Thread(() -> {
            try {
                Socket socket = new Socket();
                socket.connect(new java.net.InetSocketAddress(h, port), 3000);
                Session session = new Session(socket, true, identity, nickname, tcpPort,
                        recvDir, this);
                session.start();
            } catch (IOException e) {
                notify("拨号 " + h + ":" + port + " 失败: " + e.getMessage());
            }
        }, "vechat-dial-manual").start();
    }

    /**
     * 广播到不了对端时（跨 /24、AP 隔离）主动扫网段：TCP 探测 + 逐个握手，
     * 第一个握手成功的会话就是我们要找的那台。
     */
    public void scanSubnet() {
        if (scanning) {
            notify("网段扫描进行中，稍等");
            return;
        }
        scanning = true;
        new Thread(() -> {
            try {
                List<String> found = SubnetScan.sweep(9000);
                if (found.isEmpty()) {
                    notify("网段里没扫到开着的 VeChat 端口（可能不在同一网络）");
                    return;
                }
                notify("扫到 " + found.size() + " 个开放端口，逐个握手…");
                for (String s : found) {
                    if (hasReadyPeer()) return;
                    int idx = s.lastIndexOf(':');
                    String ip = s.substring(0, idx);
                    int port = Integer.parseInt(s.substring(idx + 1));
                    dialQuiet(ip, port);
                    for (int i = 0; i < 16 && !hasReadyPeer(); i++) {
                        try {
                            Thread.sleep(100);
                        } catch (InterruptedException e) {
                            return;
                        }
                    }
                }
                if (!hasReadyPeer()) notify("端口都连上了但握手没过，对面可能不是 VeChat");
            } finally {
                scanning = false;
            }
        }, "vechat-sweep").start();
    }

    private boolean hasReadyPeer() {
        synchronized (peersLock) {
            for (Peer p : peers.values()) {
                if (p.session != null && p.session.isReady()) return true;
            }
        }
        return false;
    }

    /** 扫描用的静默拨号：失败不逐条刷日志，扫 2000 多个地址时不至于刷屏。 */
    private void dialQuiet(String host, int port) {
        new Thread(() -> {
            try {
                Socket socket = new Socket();
                socket.connect(new java.net.InetSocketAddress(host, port), 3000);
                Session session = new Session(socket, true, identity, nickname, tcpPort,
                        recvDir, this);
                session.start();
            } catch (IOException ignored) {
                // 探测阶段本来就可能有主机中途关端口
            }
        }, "vechat-dial-quiet").start();
    }

    /** 自动发现开关：关掉只停周期性外发，被动接收还在。 */
    public void setAutoDiscovery(boolean on) {
        if (discovery != null) discovery.setAutoSendEnabled(on);
    }

    public boolean isAutoDiscoveryOn() {
        return discovery == null || discovery.isAutoSendEnabled();
    }

    /** 立刻再广播一轮（广播包被丢或刚开机时用）。 */
    public void rescan() {
        if (discovery != null) discovery.sendNow();
        notify("已重新广播");
    }

    public int getDiscoveryPort() {
        return discovery == null ? -1 : discovery.getListenPort();
    }

    public int getDiscoveryReceived() {
        return discovery == null ? 0 : discovery.getReceivedCount();
    }

    public int getDiscoveryPeerPackets() {
        return discovery == null ? 0 : discovery.getPeerPackets();
    }

    public long getDiscoveryLastAt() {
        return discovery == null ? 0 : discovery.getLastReceivedAt();
    }

    /** 被拨号方在收到 hello 之前还不知道 nodeId，先用地址挂到最近的 peer 上。 */
    private void attach(String remoteIp, Session session) {
        synchronized (peersLock) {
            for (Peer p : peers.values()) {
                if (remoteIp.equals(p.ip) && p.session == null) {
                    p.session = session;
                    return;
                }
            }
        }
    }

    // ---------- 发送 ----------

    public boolean sendChat(Peer peer, String text) {
        if (peer == null || peer.session == null || !peer.session.isReady()) {
            notify("会话未就绪，先连接对端");
            return false;
        }
        boolean ok = peer.session.sendChat(text);
        if (ok) notifyChat(peer, text, true, System.currentTimeMillis() / 1000.0);
        return ok;
    }

    public void sendFile(Peer peer, File file) {
        if (peer == null || peer.session == null || !peer.session.isReady()) {
            notify("会话未就绪，先连接对端");
            return;
        }
        new Thread(() -> {
            try {
                peer.session.sendFile(file, file.length());
                notify("已发送 " + file.getName());
            } catch (Exception e) {
                notify("发送失败: " + e.getMessage());
            }
        }, "vechat-send").start();
    }

    // ---------- 会话回调 ----------

    @Override
    public void onReady(Session session) {
        Peer owner = ownerOf(session);
        if (owner == null) {
            synchronized (peersLock) {
                String nodeId = session.getPeerNodeId();
                Peer p = peers.get(nodeId);
                if (p == null) {
                    p = new Peer(nodeId, session.getPeerAddress(), session.getPeerNickname(),
                            session.getPeerTcpPort());
                    peers.put(nodeId, p);
                }
                p.session = session;
                p.lastSeen = System.currentTimeMillis();
            }
        }
        Peer ready = ownerOf(session);
        if (ready == null) ready = findByNodeId(session.getPeerNodeId());
        notifyPeers();
        for (Listener l : listenersSnapshot()) l.onSessionReady(ready);
    }

    @Override
    public void onChat(Session session, String text, double ts) {
        notifyChat(ownerOf(session), text, false, ts);
    }

    @Override
    public void onFileBegin(Session session, String fileId, String name, long size) {
        notify("正在接收 " + name + "（" + size + " 字节）");
    }

    @Override
    public void onFileProgress(Session session, String fileId, String name,
                               long received, long total) {
        Peer p = ownerOf(session);
        for (Listener l : listenersSnapshot()) l.onFileProgress(p, name, received, total);
    }

    @Override
    public void onFileComplete(Session session, String fileId, String name, String path,
                               boolean ok, String error) {
        Peer p = ownerOf(session);
        String shownPath = path;
        String note = "";
        if (ok && path != null && !path.isEmpty() && context != null) {
            try {
                // 私有目录用户摸不到，复制一份到 下载/VeChat
                shownPath = Exporter.publish(context, new File(path), name);
            } catch (Exception e) {
                note = "（导出到下载目录失败：" + e.getMessage() + "）";
            }
        }
        for (Listener l : listenersSnapshot()) l.onFileDone(p, name, shownPath, ok, error + note);
    }

    @Override
    public void onClosed(Session session, String reason) {
        Peer p = ownerOf(session);
        if (p != null && p.session == session) p.session = null;
        for (Listener l : listenersSnapshot()) l.onSessionClosed(p, reason);
        notifyPeers();
    }

    private Peer ownerOf(Session session) {
        synchronized (peersLock) {
            for (Peer p : peers.values()) {
                if (p.session == session) return p;
            }
        }
        String nodeId = session == null ? null : session.getPeerNodeId();
        if (nodeId != null) {
            synchronized (peersLock) {
                return peers.get(nodeId);
            }
        }
        return null;
    }

    // ---------- 监听器 ----------

    public void addListener(Listener l) {
        if (l != null && !listeners.contains(l)) listeners.add(l);
    }

    public void removeListener(Listener l) {
        listeners.remove(l);
    }

    private List<Listener> listenersSnapshot() {
        synchronized (listeners) {
            return new ArrayList<>(listeners);
        }
    }

    public List<Peer> snapshotPeers() {
        synchronized (peersLock) {
            if (peers.isEmpty()) return Collections.emptyList();
            return new ArrayList<>(peers.values());
        }
    }

    private void notifyPeers() {
        for (Listener l : listenersSnapshot()) l.onPeersChanged();
    }

    private void notifyChat(Peer peer, String text, boolean outgoing, double ts) {
        for (Listener l : listenersSnapshot()) l.onChat(peer, text, outgoing, ts);
    }

    private void notify(String message) {
        Log.i(TAG, message);
        for (Listener l : listenersSnapshot()) l.onNotice(message);
    }
}
