package com.vechat.app;

import android.util.Log;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * 广播跨不了子网时的兜底手段：对本地 Wi-Fi 网卡所在 /24 以及前后各一个 /24
 * 做一次 TCP 端口探测（5000/5001/5002），把连得上的 host:port 返回。
 *
 * <p>为什么需要它：`255.255.255.255` 不会被路由器转发，定向广播（如
 * 10.22.61.255）只覆盖本 /24。手机在 10.22.62.x、电脑在 10.22.61.x 这种
 * 校园网里，双方的广播都到不了对方，但单向 TCP 是通的，所以只能主动扫。
 *
 * <p>扫描范围刻意限制在私有地址的相邻 /24，且排除 rmnet 等蜂窝网卡，
 * 不会去碰运营商网络。
 */
final class SubnetScan {

    private static final String TAG = "SubnetScan";
    private static final int CONNECT_TIMEOUT_MS = 300;
    private static final int THREADS = 96;

    private SubnetScan() {}

    /** 只取 Wi-Fi / 有线 / 热点网卡的 IPv4 地址。 */
    static List<String> localIpv4() {
        List<String> out = new ArrayList<>();
        try {
            for (NetworkInterface nif : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!nif.isUp() || nif.isLoopback()) continue;
                String name = nif.getName().toLowerCase();
                if (!(name.startsWith("wlan") || name.startsWith("eth")
                        || name.startsWith("ap") || name.startsWith("br"))) {
                    continue;
                }
                for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                    InetAddress a = ia.getAddress();
                    if (a instanceof Inet4Address) {
                        String ip = a.getHostAddress();
                        if (isPrivate(ip)) out.add(ip);
                    }
                }
            }
        } catch (Exception e) {
            Log.w(TAG, "枚举网卡失败: " + e.getMessage());
        }
        return out;
    }

    private static boolean isPrivate(String ip) {
        String[] q = ip.split("\\.");
        if (q.length != 4) return false;
        int a = Integer.parseInt(q[0]);
        int b = Integer.parseInt(q[1]);
        if (a == 10) return true;
        if (a == 172 && b >= 16 && b <= 31) return true;
        if (a == 192 && b == 168) return true;
        return false;
    }

    /**
     * 探测并把「端口连得上」的 host:port 返回，形如 "10.22.61.219:5000"。
     *
     * @param budgetMs 最长耗时，超时就返回已扫到的结果
     */
    static List<String> sweep(long budgetMs) {
        Set<String> hosts = new LinkedHashSet<>();
        for (String ip : localIpv4()) {
            String[] q = ip.split("\\.");
            int c = Integer.parseInt(q[2]);
            for (int dc = -1; dc <= 1; dc++) {
                int cc = c + dc;
                if (cc < 0 || cc > 255) continue;
                for (int h = 1; h <= 254; h++) {
                    String cand = q[0] + "." + q[1] + "." + cc + "." + h;
                    if (!cand.equals(ip)) hosts.add(cand);
                }
            }
        }
        List<String> result = new ArrayList<>();
        if (hosts.isEmpty()) return result;

        ExecutorService pool = Executors.newFixedThreadPool(THREADS);
        java.util.concurrent.CompletionService<String> cs =
                new java.util.concurrent.ExecutorCompletionService<>(pool);
        int submitted = 0;
        long deadline = System.currentTimeMillis() + budgetMs;
        try {
            for (String host : hosts) {
                for (int i = 0; i < Config.DISCOVERY_PORT_SPAN; i++) {
                    final String h = host;
                    final int port = Config.TCP_PORT + i;
                    cs.submit(() -> probe(h, port) ? h + ":" + port : null);
                    submitted++;
                }
            }
            int done = 0;
            while (done < submitted) {
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) break;
                java.util.concurrent.Future<String> f;
                try {
                    f = cs.poll(Math.min(left, 200), TimeUnit.MILLISECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
                if (f == null) continue;
                done++;
                try {
                    String r = f.get();
                    if (r != null) result.add(r);
                } catch (Exception ignored) {
                    // 单个探测失败不影响整体
                }
            }
        } finally {
            pool.shutdownNow();
        }
        return result;
    }

    private static boolean probe(String host, int port) {
        try (Socket s = new Socket()) {
            s.connect(new InetSocketAddress(host, port), CONNECT_TIMEOUT_MS);
            return true;
        } catch (Exception e) {
            return false;
        }
    }
}
