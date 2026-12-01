package com.vechat.app;

import org.bouncycastle.crypto.digests.SHA256Digest;
import org.bouncycastle.crypto.generators.HKDFBytesGenerator;
import org.bouncycastle.crypto.params.HKDFParameters;
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters;
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.X25519PublicKeyParameters;
import org.bouncycastle.crypto.signers.Ed25519Signer;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Base64;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * 与桌面端 core/crypto.py 逐字节兼容的实现。
 *
 * <p>关键点（照抄会踩坑的地方）：
 * <ul>
 *   <li>HKDF salt = "|".join(sorted([self_id, peer_id]))，info = "vechat/session/v1"，输出 64 字节</li>
 *   <li>按 node_id 字典序分方向：小的发 okm[0:32]、收 okm[32:]；大的反过来</li>
 *   <li>AES-256-GCM，nonce 12 字节随机，AAD = "VECHAT-ENC-V1"</li>
 *   <li>hello 签名载荷 = "vechat/hello/v2|" + node_id + "|" + 会话公钥原始 32 字节</li>
 * </ul>
 */
public final class Crypto {

    private Crypto() {}

    public static final int KEY_LEN = 32;
    public static final int NONCE_LEN = 12;
    public static final byte[] HKDF_INFO = "vechat/session/v1".getBytes(StandardCharsets.UTF_8);
    public static final byte[] AAD = "VECHAT-ENC-V1".getBytes(StandardCharsets.UTF_8);
    public static final byte[] HELLO_SIGN_PREFIX = "vechat/hello/v2|".getBytes(StandardCharsets.UTF_8);

    private static final SecureRandom RNG = new SecureRandom();

    // ---------- X25519 会话密钥 ----------

    public static X25519PrivateKeyParameters generateSessionKey() {
        return new X25519PrivateKeyParameters(RNG);
    }

    public static byte[] sessionPublicRaw(X25519PrivateKeyParameters priv) {
        return priv.generatePublicKey().getEncoded();
    }

    public static String publicKeyB64(X25519PrivateKeyParameters priv) {
        return b64(sessionPublicRaw(priv));
    }

    public static X25519PublicKeyParameters parsePublicKey(String b64) throws CryptoException {
        byte[] raw = unb64Strict(b64, "public key");
        if (raw.length != 32) {
            throw new CryptoException("public key must be 32 bytes, got " + raw.length);
        }
        return new X25519PublicKeyParameters(raw, 0);
    }

    /**
     * 派生 (sendKey, recvKey)。两端算出的 okm 相同，靠 node_id 字典序分方向，
     * 保证同一把密钥不会在两个方向上复用 nonce。
     */
    public static byte[][] deriveKeys(X25519PrivateKeyParameters priv,
                                      X25519PublicKeyParameters peerPub,
                                      String selfId, String peerId) throws CryptoException {
        byte[] shared = new byte[32];
        priv.generateSecret(peerPub, shared, 0);
        if (shared == null || shared.length != 32) {
            throw new CryptoException("key exchange failed");
        }
        if (isAllZero(shared)) {
            throw new CryptoException("invalid shared secret (low order point)");
        }

        String salt = selfId.compareTo(peerId) <= 0 ? selfId + "|" + peerId : peerId + "|" + selfId;

        HKDFBytesGenerator hkdf = new HKDFBytesGenerator(new SHA256Digest());
        hkdf.init(new HKDFParameters(shared, salt.getBytes(StandardCharsets.UTF_8), HKDF_INFO));
        byte[] okm = new byte[KEY_LEN * 2];
        hkdf.generateBytes(okm, 0, okm.length);

        byte[] first = Arrays.copyOfRange(okm, 0, KEY_LEN);
        byte[] second = Arrays.copyOfRange(okm, KEY_LEN, KEY_LEN * 2);
        // python: if self_id < peer_id: (first, second) else (second, first)
        return selfId.compareTo(peerId) < 0
                ? new byte[][]{first, second}
                : new byte[][]{second, first};
    }

    // ---------- 报文加密 ----------

    public static JSONObject encrypt(byte[] key, JSONObject inner) throws CryptoException {
        byte[] nonce = new byte[NONCE_LEN];
        RNG.nextBytes(nonce);
        return encryptWithNonce(key, inner, nonce);
    }

    /** 只给测试用：固定 nonce 才能和 Python 端的密文逐字节比对。 */
    static JSONObject encryptWithNonce(byte[] key, JSONObject inner, byte[] nonce)
            throws CryptoException {
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(128, nonce));
            cipher.updateAAD(AAD);
            byte[] ct = cipher.doFinal(inner.toString().getBytes(StandardCharsets.UTF_8));

            JSONObject env = new JSONObject();
            env.put("type", Protocol.ENVELOPE_ENC);
            env.put("nonce", b64(nonce));
            env.put("data", b64(ct));
            return env;
        } catch (Exception e) {
            throw new CryptoException("encrypt failed: " + e.getMessage());
        }
    }

    public static JSONObject decrypt(byte[] key, JSONObject env) throws CryptoException {
        if (env == null || !Protocol.ENVELOPE_ENC.equals(env.optString("type"))) {
            throw new CryptoException("not an enc envelope");
        }
        byte[] nonce = unb64Strict(env.optString("nonce"), "nonce");
        byte[] ct = unb64Strict(env.optString("data"), "data");
        if (nonce.length != NONCE_LEN) {
            throw new CryptoException("nonce must be " + NONCE_LEN + " bytes, got " + nonce.length);
        }
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(128, nonce));
            cipher.updateAAD(AAD);
            byte[] pt = cipher.doFinal(ct);
            JSONObject inner = new JSONObject(new String(pt, StandardCharsets.UTF_8));
            if (!inner.has("type")) {
                throw new CryptoException("inner message must have type");
            }
            return inner;
        } catch (CryptoException e) {
            throw e;
        } catch (Exception e) {
            // AEADBadTagException 落在这里，等价于 python 的 InvalidTag
            throw new CryptoException("decrypt failed: " + e.getMessage());
        }
    }

    // ---------- Ed25519 长期身份 ----------

    public static Ed25519PrivateKeyParameters identityFromSeed(byte[] seed) throws CryptoException {
        if (seed == null || seed.length != 32) {
            throw new CryptoException("identity seed must be 32 bytes");
        }
        return new Ed25519PrivateKeyParameters(seed, 0);
    }

    public static Ed25519PrivateKeyParameters generateIdentity() {
        return new Ed25519PrivateKeyParameters(RNG);
    }

    public static String identityPublicB64(Ed25519PrivateKeyParameters priv) {
        return b64(priv.generatePublicKey().getEncoded());
    }

    public static Ed25519PublicKeyParameters parseIdentityKey(String b64) throws CryptoException {
        byte[] raw = unb64Strict(b64, "identity key");
        if (raw.length != 32) {
            throw new CryptoException("identity key must be 32 bytes, got " + raw.length);
        }
        return new Ed25519PublicKeyParameters(raw, 0);
    }

    public static String signHello(Ed25519PrivateKeyParameters identity,
                                   String nodeId, byte[] sessionPubRaw) throws CryptoException {
        if (sessionPubRaw == null || sessionPubRaw.length != 32) {
            throw new CryptoException("session public key must be 32 bytes");
        }
        byte[] payload = helloPayload(nodeId, sessionPubRaw);
        Ed25519Signer signer = new Ed25519Signer();
        signer.init(true, identity);
        signer.update(payload, 0, payload.length);
        return b64(signer.generateSignature());
    }

    public static boolean verifyHello(Ed25519PublicKeyParameters identityPub,
                                      String nodeId, byte[] sessionPubRaw, String signatureB64) {
        if (signatureB64 == null || signatureB64.isEmpty()) return false;
        byte[] sig;
        try {
            sig = unb64Strict(signatureB64, "signature");
        } catch (CryptoException e) {
            return false;
        }
        if (sig.length != 64) return false;
        Ed25519Signer signer = new Ed25519Signer();
        signer.init(false, identityPub);
        byte[] payload = helloPayload(nodeId, sessionPubRaw);
        signer.update(payload, 0, payload.length);
        return signer.verifySignature(sig);
    }

    private static byte[] helloPayload(String nodeId, byte[] sessionPubRaw) {
        byte[] id = nodeId.getBytes(StandardCharsets.UTF_8);
        byte[] out = new byte[HELLO_SIGN_PREFIX.length + id.length + 1 + sessionPubRaw.length];
        int p = 0;
        System.arraycopy(HELLO_SIGN_PREFIX, 0, out, p, HELLO_SIGN_PREFIX.length);
        p += HELLO_SIGN_PREFIX.length;
        System.arraycopy(id, 0, out, p, id.length);
        p += id.length;
        out[p++] = '|';
        System.arraycopy(sessionPubRaw, 0, out, p, sessionPubRaw.length);
        return out;
    }

    // ---------- 指纹 ----------

    /** 单个公钥指纹：sha256 前 16 个 hex。 */
    public static String fingerprint(byte[] rawPub) throws CryptoException {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(rawPub);
            return toHex(digest).substring(0, 16);
        } catch (Exception e) {
            throw new CryptoException("sha256 unavailable");
        }
    }

    public static String fingerprint(String b64Pub) throws CryptoException {
        return fingerprint(unb64Strict(b64Pub, "key"));
    }

    /** 会话指纹：双方身份公钥排序后一起哈希，两端算出的一定相同。 */
    public static String sessionFingerprint(String selfPubB64, String peerPubB64) throws CryptoException {
        byte[] a = unb64Strict(selfPubB64, "self identity key");
        byte[] b = unb64Strict(peerPubB64, "peer identity key");
        int cmp = compareUnsigned(a, b);
        byte[] first = cmp <= 0 ? a : b;
        byte[] second = cmp <= 0 ? b : a;
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            md.update("vechat-session-fingerprint:".getBytes(StandardCharsets.UTF_8));
            md.update(first);
            md.update(second);
            return toHex(md.digest()).substring(0, 16);
        } catch (Exception e) {
            throw new CryptoException("sha256 unavailable");
        }
    }

    // ---------- 杂项 ----------

    public static String sha256Hex(byte[] data) {
        try {
            return toHex(MessageDigest.getInstance("SHA-256").digest(data));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    public static String b64(byte[] raw) {
        return Base64.getEncoder().encodeToString(raw);
    }

    public static byte[] unb64Strict(String value, String what) throws CryptoException {
        if (value == null || value.isEmpty()) {
            throw new CryptoException(what + " missing");
        }
        try {
            return Base64.getDecoder().decode(value);
        } catch (IllegalArgumentException e) {
            throw new CryptoException("invalid base64 " + what);
        }
    }

    public static String toHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            sb.append(Character.forDigit((b >> 4) & 0xF, 16));
            sb.append(Character.forDigit(b & 0xF, 16));
        }
        return sb.toString();
    }

    /**
     * 按无符号字节序比较。Java 的 byte 有符号，直接 Arrays.compare 会在
     * 0x80 以上的字节上给出与 Python bytes 排序相反的结果，指纹就会对不上。
     */
    static int compareUnsigned(byte[] a, byte[] b) {
        int n = Math.min(a.length, b.length);
        for (int i = 0; i < n; i++) {
            int x = a[i] & 0xFF;
            int y = b[i] & 0xFF;
            if (x != y) return x - y;
        }
        return a.length - b.length;
    }

    private static boolean isAllZero(byte[] data) {
        for (byte b : data) {
            if (b != 0) return false;
        }
        return true;
    }

    public static class CryptoException extends Exception {
        public CryptoException(String message) {
            super(message);
        }
    }
}
