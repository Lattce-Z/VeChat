package com.vechat.app;

import android.util.Log;

import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters;
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.X25519PublicKeyParameters;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Socket;
import java.security.MessageDigest;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 一条 TCP 连接及其全部状态：握手、加密、聊天、文件收发。
 *
 * <p>对齐桌面端 core/session.py 的状态机：
 * <ul>
 *   <li>拨号方连上后立刻发 hello；被动方收到并验签后才回自己的 hello</li>
 *   <li>握手期 5 秒超时；任何步骤失败都只说 "handshake failed" 并关闭</li>
 *   <li>握手完成后只接受 enc 信封，明文报文一律视为协议错误</li>
 * </ul>
 */
public final class Session {

    private static final String TAG = "VeChat.Session";

    public interface Listener {
        void onReady(Session session);

        void onChat(Session session, String text, double ts);

        void onFileBegin(Session session, String fileId, String name, long size);

        void onFileProgress(Session session, String fileId, String name, long received, long total);

        void onFileComplete(Session session, String fileId, String name, String path,
                            boolean ok, String error);

        void onClosed(Session session, String reason);
    }

    private final Socket socket;
    private final boolean dialer;
    private final Identity.Ident me;
    private final String selfNickname;
    private final int selfTcpPort;
    private final File recvDir;
    private final Listener listener;

    private final X25519PrivateKeyParameters sessionKey = Crypto.generateSessionKey();
    private final String sessionPubB64 = Crypto.publicKeyB64(sessionKey);

    private final Object sendLock = new Object();
    private final Object stateLock = new Object();
    private final Object filesLock = new Object();

    private final AtomicBoolean closed = new AtomicBoolean(false);
    private volatile boolean ready = false;
    /** 最近一次发送失败的原因（给界面显示用，不再静默返回 false）。 */
    private volatile String lastSendError = "";
    private volatile boolean helloSent = false;

    private byte[] sendKey;
    private byte[] recvKey;

    private String peerNodeId;
    private String peerNickname = "";
    private int peerTcpPort;
    private String peerIdentityB64 = "";
    private String fingerprint = "";
    private String identityFingerprint = "";

    private final Map<String, Incoming> incoming = new HashMap<>();
    private Thread recvThread;
    private Thread helloTimer;
    private volatile String closeReason = "";

    public Session(Socket socket, boolean dialer, Identity.Ident me, String selfNickname,
                   int selfTcpPort, File recvDir, Listener listener) {
        this.socket = socket;
        this.dialer = dialer;
        this.me = me;
        this.selfNickname = selfNickname;
        this.selfTcpPort = selfTcpPort;
        this.recvDir = recvDir;
        this.listener = listener;
    }

    public boolean isReady() {
        return ready && !closed.get();
    }

    public String getPeerNodeId() { return peerNodeId; }

    public String getPeerNickname() { return peerNickname; }

    public int getPeerTcpPort() { return peerTcpPort; }

    public String getFingerprint() { return fingerprint; }

    public String getIdentityFingerprint() { return identityFingerprint; }

    public String getPeerAddress() {
        return socket.getInetAddress() == null ? "?" : socket.getInetAddress().getHostAddress();
    }

    // ---------- 生命周期 ----------

    public void start() {
        recvThread = new Thread(this::recvLoop, "vechat-recv");
        recvThread.setDaemon(true);
        recvThread.start();

        helloTimer = new Thread(() -> {
            try {
                Thread.sleep(Config.HELLO_TIMEOUT_MS);
            } catch (InterruptedException e) {
                return;
            }
            if (!ready) close("handshake failed: timeout");
        }, "vechat-hello-timeout");
        helloTimer.setDaemon(true);
        helloTimer.start();

        if (dialer) sendHelloIfNeeded();
    }

    public void close(String reason) {
        if (!closed.compareAndSet(false, true)) return;
        closeReason = reason;
        synchronized (stateLock) {
            if (helloTimer != null) helloTimer.interrupt();
        }
        try {
            socket.close();
        } catch (IOException ignored) {
        }
        abortAllIncoming("connection closed");
        if (listener != null) {
            try {
                listener.onClosed(this, reason);
            } catch (Exception ignored) {
            }
        }
    }

    // ---------- 发送 ----------

    public boolean sendHelloIfNeeded() {
        synchronized (sendLock) {
            if (closed.get() || helloSent) return false;
            helloSent = true;
        }
        try {
            byte[] sessionPubRaw = Crypto.sessionPublicRaw(sessionKey);
            String signature = Crypto.signHello(me.privateKey, me.nodeId, sessionPubRaw);
            JSONObject hello = Protocol.makeHello(me.nodeId, selfNickname, selfTcpPort,
                    sessionPubB64, me.publicKeyB64, signature);
            boolean ok = rawSend(Protocol.encode(hello));
            if (!ok) close("send failed: hello");
            return ok;
        } catch (Exception e) {
            close("send failed: hello");
            return false;
        }
    }

    public boolean sendChat(String text) {
        try {
            return sendEncrypted(Protocol.makeChat(text, System.currentTimeMillis() / 1000.0));
        } catch (Protocol.ProtocolException e) {
            return false;
        }
    }

    public boolean sendEncrypted(JSONObject inner) {
        if (!isReady()) {
            lastSendError = "会话未就绪";
            return false;
        }
        try {
            JSONObject env = Crypto.encrypt(sendKey, inner);
            boolean ok = rawSend(Protocol.encode(env));
            if (!ok) close("send failed");
            return ok;
        } catch (Throwable t) {
            // 这里以前只 catch Exception 并 return false，界面完全看不出原因
            lastSendError = t.getClass().getSimpleName()
                    + (t.getMessage() == null ? "" : ": " + t.getMessage());
            return false;
        }
    }

    public String getLastSendError() {
        return lastSendError;
    }

    private boolean rawSend(byte[] data) {
        synchronized (sendLock) {
            if (closed.get()) {
                lastSendError = "连接已关闭";
                return false;
            }
            try {
                OutputStream out = socket.getOutputStream();
                out.write(data);
                out.flush();
                return true;
            } catch (Throwable t) {
                lastSendError = t.getClass().getSimpleName()
                        + (t.getMessage() == null ? "" : ": " + t.getMessage());
                return false;
            }
        }
    }

    /** 分块发送本地文件，整块走同一条加密通道。 */
    public void sendFile(File file, long totalProgressHint) throws Exception {
        long size = file.length();
        String fileId = java.util.UUID.randomUUID().toString().replace("-", "");
        String name = Protocol.sanitizeFilename(file.getName());

        if (!sendEncryptedSafe(Protocol.makeFileBegin(fileId, name, size))) {
            throw new IOException("会话未就绪，无法发送文件");
        }

        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        int seq = 0;
        long lastEmit = 0;
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] buf = new byte[Config.FILE_CHUNK_SIZE];
            int n;
            while ((n = in.read(buf)) > 0) {
                byte[] chunk = new byte[n];
                System.arraycopy(buf, 0, chunk, 0, n);
                digest.update(chunk);
                if (!sendEncryptedSafe(Protocol.makeFileChunk(fileId, seq, Crypto.b64(chunk)))) {
                    throw new IOException("发送中断，连接已断开");
                }
                seq++;
                long now = System.currentTimeMillis();
                if (listener != null && now - lastEmit >= Config.FILE_PROGRESS_INTERVAL_MS) {
                    lastEmit = now;
                    listener.onFileProgress(this, fileId, name, (long) seq * Config.FILE_CHUNK_SIZE,
                            Math.max(size, 1));
                }
            }
        }
        if (!sendEncryptedSafe(Protocol.makeFileEnd(fileId, Crypto.toHex(digest.digest())))) {
            throw new IOException("发送中断，连接已断开");
        }
    }

    private boolean sendEncryptedSafe(JSONObject inner) {
        return sendEncrypted(inner);
    }

    // ---------- 接收 ----------

    private void recvLoop() {
        LineReader reader = null;
        try {
            reader = new LineReader(socket.getInputStream());
            while (!closed.get()) {
                byte[] line = reader.readLine(Protocol.MAX_LINE + 1);
                if (line == null) {
                    close("connection closed by peer");
                    return;
                }
                if (line.length > Protocol.MAX_LINE) {
                    close("protocol error: line too long");
                    return;
                }

                JSONObject env = Protocol.decodeLine(line, line.length);

                if (!ready) {
                    if (!Protocol.ENVELOPE_HELLO.equals(env.optString("type"))) {
                        close("handshake failed: expected hello");
                        return;
                    }
                    String failure = onHello(env);
                    if (failure != null) {
                        close("handshake failed: " + failure);
                        return;
                    }
                    continue;
                }

                if (!Protocol.ENVELOPE_ENC.equals(env.optString("type"))) {
                    close("protocol error: expected encrypted message");
                    return;
                }
                JSONObject inner;
                try {
                    inner = Crypto.decrypt(recvKey, env);
                } catch (Crypto.CryptoException e) {
                    close("decrypt failed");
                    return;
                }
                dispatch(inner);
            }
        } catch (Protocol.ProtocolException e) {
            close("protocol error: " + e.getMessage());
        } catch (IOException e) {
            close("connection error");
        }
    }

    /** 成功返回 null，失败返回原因（只给日志看，对端只收到 handshake failed）。 */
    private String onHello(JSONObject env) throws Protocol.ProtocolException {
        if (env.optInt("version", -1) != Config.PROTOCOL_VERSION) return "version mismatch";

        String nodeId = env.optString("node_id", "");
        if (nodeId.isEmpty() || nodeId.equals(me.nodeId)) return "invalid node_id";

        String nickname = env.optString("nickname", "");
        if (nickname.isEmpty()) return "invalid nickname";

        int tcpPort = env.optInt("tcp_port", -1);
        if (tcpPort <= 0 || tcpPort > 65535) return "invalid tcp_port";

        Ed25519PublicKeyParameters peerIdentity;
        X25519PublicKeyParameters peerPub;
        try {
            peerIdentity = Crypto.parseIdentityKey(env.optString("identity_key"));
            peerPub = Crypto.parsePublicKey(env.optString("public_key"));
        } catch (Crypto.CryptoException e) {
            return "invalid public key";
        }

        boolean verified = Crypto.verifyHello(peerIdentity, nodeId,
                peerPub.getEncoded(), env.optString("signature"));
        if (!verified) return "bad hello signature";

        byte[][] keys;
        try {
            keys = Crypto.deriveKeys(sessionKey, peerPub, me.nodeId, nodeId);
        } catch (Crypto.CryptoException e) {
            return "key exchange failed";
        }

        peerNodeId = nodeId;
        peerNickname = nickname;
        peerTcpPort = tcpPort;
        peerIdentityB64 = env.optString("identity_key");
        sendKey = keys[0];
        recvKey = keys[1];
        try {
            fingerprint = Crypto.sessionFingerprint(me.publicKeyB64, peerIdentityB64);
            identityFingerprint = Crypto.fingerprint(peerIdentityB64);
        } catch (Crypto.CryptoException e) {
            return "fingerprint failed";
        }

        // 被动方在这里补发自己的 hello；拨号方早就发过，直接跳过
        sendHelloIfNeeded();
        if (closed.get()) return "closed during hello";

        ready = true;
        synchronized (stateLock) {
            if (helloTimer != null) helloTimer.interrupt();
        }
        if (listener != null) {
            try {
                listener.onReady(this);
            } catch (Exception ignored) {
            }
        }
        return null;
    }

    private void dispatch(JSONObject inner) {
        String kind = inner.optString("type", "");
        switch (kind) {
            case Protocol.INNER_CHAT: {
                String text = inner.optString("text", null);
                if (text == null) return;
                double ts = inner.optDouble("ts", System.currentTimeMillis() / 1000.0);
                if (listener != null) listener.onChat(this, text, ts);
                break;
            }
            case Protocol.INNER_FILE_BEGIN:
                onFileBegin(inner);
                break;
            case Protocol.INNER_FILE_CHUNK:
                onFileChunk(inner);
                break;
            case Protocol.INNER_FILE_END:
                onFileEnd(inner);
                break;
            case Protocol.INNER_FILE_ABORT:
                onFileAbort(inner);
                break;
            default:
                break;
        }
    }

    // ---------- 文件接收 ----------

    private static final class Incoming {
        final String fileId;
        final String name;
        final long size;
        final File partFile;
        final FileOutputStream out;
        long received;
        int nextSeq;
        final MessageDigest digest;

        Incoming(String fileId, String name, long size, File partFile, FileOutputStream out,
                 MessageDigest digest) {
            this.fileId = fileId;
            this.name = name;
            this.size = size;
            this.partFile = partFile;
            this.out = out;
            this.digest = digest;
        }
    }

    private void onFileBegin(JSONObject inner) {
        String fileId = inner.optString("file_id", "");
        if (fileId.isEmpty()) return;
        String name = inner.optString("name", "");
        long size = inner.optLong("size", -1);

        if (name.isEmpty()) {
            reject(fileId, name, "文件名不合法");
            return;
        }
        if (size < 0) {
            reject(fileId, name, "文件大小不合法");
            return;
        }
        if (size > Config.MAX_FILE_SIZE) {
            reject(fileId, name, "文件超过上限");
            return;
        }
        synchronized (filesLock) {
            if (incoming.containsKey(fileId)) {
                reject(fileId, name, "重复的 file_id");
                return;
            }
            if (incoming.size() >= Config.MAX_ACTIVE_INCOMING) {
                reject(fileId, name, "同时接收的文件过多");
                return;
            }
        }

        String safeName = Protocol.sanitizeFilename(name);
        File partFile = uniqueTarget(safeName, ".part");
        FileOutputStream out;
        try {
            if (!recvDir.exists() && !recvDir.mkdirs()) throw new IOException("mkdir failed");
            out = new FileOutputStream(partFile, false);
        } catch (IOException e) {
            reject(fileId, name, "无法写入接收目录: " + e.getMessage());
            return;
        }

        Incoming rec;
        try {
            rec = new Incoming(fileId, safeName, size, partFile, out,
                    MessageDigest.getInstance("SHA-256"));
        } catch (Exception e) {
            try { out.close(); } catch (IOException ignored) {}
            reject(fileId, name, "hash init failed");
            return;
        }
        synchronized (filesLock) {
            incoming.put(fileId, rec);
        }
        if (listener != null) listener.onFileBegin(this, fileId, safeName, size);
    }

    private void onFileChunk(JSONObject inner) {
        String fileId = inner.optString("file_id", "");
        Incoming rec;
        synchronized (filesLock) {
            rec = incoming.get(fileId);
        }
        if (rec == null) {
            abortPeer(fileId, "unknown file_id");
            return;
        }
        int seq = inner.optInt("seq", -1);
        if (seq != rec.nextSeq) {
            failIncoming(rec, "文件块顺序错误");
            return;
        }
        byte[] raw;
        try {
            raw = Crypto.unb64Strict(inner.optString("data", ""), "file chunk");
        } catch (Crypto.CryptoException e) {
            failIncoming(rec, "文件块编码错误");
            return;
        }
        if (rec.received + raw.length > rec.size) {
            failIncoming(rec, "超出声明的文件大小");
            return;
        }
        try {
            rec.out.write(raw);
        } catch (IOException e) {
            failIncoming(rec, "写入失败: " + e.getMessage());
            return;
        }
        rec.received += raw.length;
        rec.nextSeq++;
        rec.digest.update(raw);
        if (listener != null) {
            listener.onFileProgress(this, rec.fileId, rec.name, rec.received, rec.size);
        }
    }

    private void onFileEnd(JSONObject inner) {
        String fileId = inner.optString("file_id", "");
        Incoming rec;
        synchronized (filesLock) {
            rec = incoming.get(fileId);
        }
        if (rec == null) return;

        String sha = inner.optString("sha256", "");
        String actual = Crypto.toHex(rec.digest.digest());
        if (sha.isEmpty() || rec.received != rec.size || !actual.equals(sha.toLowerCase())) {
            failIncoming(rec, "文件校验失败（大小或哈希不一致）");
            return;
        }

        synchronized (filesLock) {
            incoming.remove(fileId);
        }
        try {
            rec.out.close();
        } catch (IOException ignored) {}
        File finalFile = uniqueTarget(rec.name, "");
        boolean moved = rec.partFile.renameTo(finalFile);
        if (!moved) {
            notifyComplete(fileId, rec.name, "", false, "重命名失败");
            return;
        }
        if (listener != null) {
            listener.onFileProgress(this, fileId, rec.name, rec.size, rec.size);
            listener.onFileComplete(this, fileId, rec.name, finalFile.getAbsolutePath(), true, "");
        }
    }

    private void onFileAbort(JSONObject inner) {
        String fileId = inner.optString("file_id", "");
        String reason = inner.optString("reason", "对方中止了传输");
        Incoming rec;
        synchronized (filesLock) {
            rec = incoming.remove(fileId);
        }
        if (rec == null) return;
        try { rec.out.close(); } catch (IOException ignored) {}
        rec.partFile.delete();
        notifyComplete(fileId, rec.name, "", false, reason);
    }

    private void failIncoming(Incoming rec, String reason) {
        synchronized (filesLock) {
            incoming.remove(rec.fileId);
        }
        try { rec.out.close(); } catch (IOException ignored) {}
        rec.partFile.delete();
        abortPeer(rec.fileId, reason);
        notifyComplete(rec.fileId, rec.name, "", false, reason);
    }

    private void abortAllIncoming(String reason) {
        Map<String, Incoming> snapshot;
        synchronized (filesLock) {
            snapshot = new HashMap<>(incoming);
            incoming.clear();
        }
        for (Incoming rec : snapshot.values()) {
            try { rec.out.close(); } catch (IOException ignored) {}
            rec.partFile.delete();
            notifyComplete(rec.fileId, rec.name, "", false, reason);
        }
    }

    private void reject(String fileId, String name, String reason) {
        abortPeer(fileId, reason);
        notifyComplete(fileId, name, "", false, reason);
    }

    private void abortPeer(String fileId, String reason) {
        if (!isReady()) return;
        try {
            sendEncrypted(Protocol.makeFileAbort(fileId, reason));
        } catch (Protocol.ProtocolException ignored) {
        }
    }

    private void notifyComplete(String fileId, String name, String path, boolean ok, String error) {
        if (listener != null) {
            listener.onFileComplete(this, fileId, name == null ? "?" : name, path, ok, error);
        }
    }

    /** 接收目录里重名文件加 (1)(2)，避免互相覆盖。 */
    private File uniqueTarget(String name, String suffix) {
        File target = new File(recvDir, name + suffix);
        if (!target.exists()) return target;
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        String ext = dot > 0 ? name.substring(dot) : "";
        for (int i = 1; i < 1000; i++) {
            target = new File(recvDir, stem + " (" + i + ")" + ext + suffix);
            if (!target.exists()) return target;
        }
        return new File(recvDir, System.currentTimeMillis() + "-" + name + suffix);
    }

    /** 8 KiB 缓冲的逐行读取，同时能硬性拦住超长行。 */
    private static final class LineReader {
        private final InputStream in;
        private final byte[] buf = new byte[8192];
        private int pos = 0;
        private int len = 0;
        private boolean eof = false;

        LineReader(InputStream in) {
            this.in = in;
        }

        byte[] readLine(int max) throws IOException {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            while (true) {
                if (pos >= len) {
                    if (eof && out.size() == 0) return null;
                    len = in.read(buf);
                    pos = 0;
                    if (len <= 0) {
                        eof = true;
                        if (out.size() == 0) return null;
                        return out.toByteArray();
                    }
                }
                byte b = buf[pos++];
                if (b == '\n') return out.toByteArray();
                if (b == '\r') continue;
                out.write(b);
                if (out.size() > max) throw new IOException("line too long");
            }
        }
    }
}
