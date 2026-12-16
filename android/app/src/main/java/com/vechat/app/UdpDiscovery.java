package com.vechat.app;

import android.content.Context;
import android.net.wifi.WifiManager;
import android.util.Log;

import org.json.JSONObject;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * UDP 局域网发现，行为对齐 core/udp_discovery.py。
 *
 * <p>Android 与桌面的三个差异（不改必挂）：
 * <ol>
 *   <li>必须持有 {@link WifiManager.MulticastLock}，否则 WiFi 芯片直接丢弃广播帧；</li>
 *   <li>255.255.255.255 在部分机型 / 企业 WiFi 上不转发，所以同时按网卡掩码算定向广播；</li>
 *   <li>端口 5100 可能被系统占用，沿用 Python 侧的 DISCOVERY_PORT_SPAN 顺延策略。</li>
 * </ol>
 */
public final class UdpDiscovery {

    private static final String TAG = "VeChat.Discovery";
    public static final String MAGIC = "VECHAT_DISCOVERY";

    public interface Listener {
        void onPeerSeen(String nodeId, String ip, String nickname, int tcpPort);
    }

    private final Context context;
    private final String nickname;
    private final String nodeId;
    private final int tcpPort;
    private final Listener listener;

    private final List<Integer> candidatePorts = new ArrayList<>();
    private volatile boolean running = false;
    private int listenPort = 0;
    private volatile int receivedCount = 0;
    /** 真正来自别人的广播包数（不含本机回环收到的自己那份）。 */
    private volatile int peerPackets = 0;
    private volatile long lastReceivedAt = 0;
    /** 关掉后就不再周期性外发广播（接收照旧，别人主动播过来仍能看见）。 */
    private volatile boolean autoSendEnabled = true;

    private DatagramSocket recvSocket;
    private DatagramSocket sendSocket;
    private WifiManager.MulticastLock multicastLock;
    private Thread recvThread;
    private Thread sendThread;

    public UdpDiscovery(Context context, String nickname, String nodeId, int tcpPort,
                        Listener listener) {
        this.context = context.getApplicationContext();
        this.nickname = nickname;
        this.nodeId = nodeId;
        this.tcpPort = tcpPort;
        this.listener = listener;
        for (int i = 0; i < Math.max(1, Config.DISCOVERY_PORT_SPAN); i++) {
            candidatePorts.add(Config.DISCOVERY_PORT + i);
        }
    }

    public synchronized int start() throws Exception {
        if (running) return listenPort;
        running = true;
        acquireMulticastLock();
        bindReceiveSocket();
        sendSocket = new DatagramSocket();
        sendSocket.setBroadcast(true);

        recvThread = new Thread(this::recvLoop, "vechat-udp-recv");
        recvThread.setDaemon(true);
        recvThread.start();
        sendThread = new Thread(this::sendLoop, "vechat-udp-send");
        sendThread.setDaemon(true);
        sendThread.start();
        return listenPort;
    }

    public synchronized void stop() {
        running = false;
        for (DatagramSocket s : new DatagramSocket[]{recvSocket, sendSocket}) {
            if (s != null && !s.isClosed()) s.close();
        }
        recvSocket = null;
        sendSocket = null;
        releaseMulticastLock();
    }

    public int getListenPort() {
        return listenPort;
    }

    public int getPeerPackets() {
        return peerPackets;
    }

    public int getReceivedCount() {
        return receivedCount;
    }

    public long getLastReceivedAt() {
        return lastReceivedAt;
    }

    public void setAutoSendEnabled(boolean on) {
        autoSendEnabled = on;
    }

    public boolean isAutoSendEnabled() {
        return autoSendEnabled;
    }

    /** 立即广播一轮，不等下一个 3 秒周期。 */
    public void sendNow() {
        DatagramSocket socket = sendSocket;
        if (socket == null || !running) return;
        byte[] packet = buildPacket();
        for (InetAddress target : resolveTargets()) {
            for (int port : candidatePorts) {
                try {
                    socket.send(new DatagramPacket(packet, packet.length, target, port));
                } catch (Exception ignored) {
                }
            }
        }
    }

    // ---------- 内部 ----------

    private void acquireMulticastLock() {
        try {
            WifiManager wm = (WifiManager) context.getSystemService(Context.WIFI_SERVICE);
            if (wm == null) return;
            multicastLock = wm.createMulticastLock("vechat-discovery");
            multicastLock.setReferenceCounted(false);
            multicastLock.acquire();
        } catch (Exception e) {
            // 没有 WiFi 权限或不是 WiFi 网络时不算致命错误，退回纯广播
            Log.w(TAG, "multicast lock unavailable: " + e.getMessage());
            multicastLock = null;
        }
    }

    private void releaseMulticastLock() {
        try {
            if (multicastLock != null && multicastLock.isHeld()) multicastLock.release();
        } catch (Exception ignored) {
        }
        multicastLock = null;
    }

    /** 依次尝试候选端口；全部失败才抛异常。 */
    private void bindReceiveSocket() throws Exception {
        StringBuilder errors = new StringBuilder();
        for (int port : candidatePorts) {
            DatagramSocket socket = null;
            try {
                socket = new DatagramSocket(null);
                socket.setReuseAddress(true);
                socket.bind(new InetSocketAddress(port));
                socket.setSoTimeout(1000);
                recvSocket = socket;
                listenPort = port;
                return;
            } catch (Exception e) {
                if (socket != null) socket.close();
                errors.append(port).append(": ").append(e.getMessage()).append("; ");
            }
        }
        throw new Exception("UDP 发现端口全部不可用: " + errors);
    }

    private List<InetAddress> resolveTargets() {
        Set<String> targets = new LinkedHashSet<>();
        targets.add("255.255.255.255");
        targets.add("127.0.0.1");
        try {
            for (NetworkInterface nif : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!nif.isUp() || nif.isLoopback()) continue;
                for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                    InetAddress bcast = ia.getBroadcast();
                    if (bcast != null) targets.add(bcast.getHostAddress());
                }
            }
        } catch (Exception e) {
            Log.w(TAG, "enumerate interfaces failed: " + e.getMessage());
        }
        List<InetAddress> out = new ArrayList<>();
        for (String t : targets) {
            try {
                out.add(InetAddress.getByName(t));
            } catch (Exception ignored) {
            }
        }
        return out;
    }

    private void sendLoop() {
        byte[] packet = buildPacket();
        while (running) {
            if (!autoSendEnabled) {
                try {
                    Thread.sleep(Config.DISCOVERY_INTERVAL_MS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return;
                }
                continue;
            }
            List<InetAddress> targets = resolveTargets();
            for (InetAddress target : targets) {
                for (int port : candidatePorts) {
                    try {
                        sendSocket.send(new DatagramPacket(packet, packet.length, target, port));
                    } catch (Exception ignored) {
                        // 单个目标不通不影响其它目标
                    }
                }
            }
            try {
                Thread.sleep(Config.DISCOVERY_INTERVAL_MS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private byte[] buildPacket() {
        try {
            JSONObject o = new JSONObject();
            o.put("magic", MAGIC);
            o.put("node_id", nodeId);
            o.put("nickname", nickname);
            o.put("tcp_port", tcpPort);
            return o.toString().getBytes(StandardCharsets.UTF_8);
        } catch (Exception e) {
            return new byte[0];
        }
    }

    private void recvLoop() {
        byte[] buf = new byte[2048];
        while (running) {
            try {
                DatagramPacket p = new DatagramPacket(buf, buf.length);
                recvSocket.receive(p);
                receivedCount++;
                lastReceivedAt = System.currentTimeMillis();
                handlePacket(new String(p.getData(), 0, p.getLength(), StandardCharsets.UTF_8),
                        p.getAddress());
            } catch (java.net.SocketTimeoutException ignored) {
                // 每秒醒一次，检查 running
            } catch (Exception e) {
                if (running) Log.w(TAG, "recv loop ended: " + e.getMessage());
                return;
            }
        }
    }

    private void handlePacket(String text, InetAddress from) {
        try {
            JSONObject info = new JSONObject(text);
            if (!MAGIC.equals(info.optString("magic"))) return;
            String peerId = info.optString("node_id", "");
            // 自己发出去的广播会被本机 socket 回收到一份，要认出来丢掉
            if (peerId.isEmpty() || peerId.equals(nodeId)) return;
            int port = info.optInt("tcp_port", -1);
            if (port <= 0 || port > 65535) return;
            String name = info.optString("nickname", "unknown");
            peerPackets++;
            listener.onPeerSeen(peerId, from.getHostAddress(), name, port);
        } catch (Exception ignored) {
            // 非本协议报文，丢弃
        }
    }

    @SuppressWarnings("unused")
    private static SocketAddress address(String host, int port) {
        try {
            return new InetSocketAddress(host, port);
        } catch (Exception e) {
            return null;
        }
    }
}
