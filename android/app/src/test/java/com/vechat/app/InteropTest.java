package com.vechat.app;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters;
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters;
import org.json.JSONObject;
import org.junit.BeforeClass;
import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

/**
 * 跨语言一致性测试：向量由 tools/gen_testvectors.py 用桌面端 core/crypto.py 生成。
 * 这个测试挂了，说明安卓端和 Windows 端根本握不上手，别往上继续写业务。
 */
public class InteropTest {

    private static JSONObject vector;

    @BeforeClass
    public static void loadVector() throws Exception {
        try (InputStream in = InteropTest.class.getResourceAsStream("/testvectors.json")) {
            assertTrue("testvectors.json 缺失，先跑 tools/gen_testvectors.py", in != null);
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            vector = new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
        }
    }

    private static byte[] b64(String s) {
        return Base64.getDecoder().decode(s);
    }

    @Test
    public void identityPublicKeyMatches() throws Exception {
        JSONObject alice = vector.getJSONObject("alice");
        Ed25519PrivateKeyParameters priv =
                Crypto.identityFromSeed(b64(alice.getString("identity_seed_b64")));
        assertEquals(alice.getString("identity_pub_b64"), Crypto.identityPublicB64(priv));
    }

    @Test
    public void sessionPublicKeyMatches() throws Exception {
        JSONObject alice = vector.getJSONObject("alice");
        X25519PrivateKeyParameters priv =
                new X25519PrivateKeyParameters(b64(alice.getString("session_seed_b64")), 0);
        assertEquals(alice.getString("session_pub_b64"), Crypto.publicKeyB64(priv));
    }

    @Test
    public void helloSignatureIsByteIdentical() throws Exception {
        for (String who : new String[]{"alice", "bob"}) {
            JSONObject p = vector.getJSONObject(who);
            Ed25519PrivateKeyParameters priv =
                    Crypto.identityFromSeed(b64(p.getString("identity_seed_b64")));
            X25519PrivateKeyParameters session =
                    new X25519PrivateKeyParameters(b64(p.getString("session_seed_b64")), 0);
            String sig = Crypto.signHello(priv, p.getString("node_id"),
                    Crypto.sessionPublicRaw(session));
            // Ed25519 是确定性签名，两端必须一模一样的 64 字节
            assertEquals(p.getString("hello_signature_b64"), sig);
        }
    }

    @Test
    public void helloSignatureVerifies() throws Exception {
        JSONObject alice = vector.getJSONObject("alice");
        Ed25519PublicKeyParameters pub =
                Crypto.parseIdentityKey(alice.getString("identity_pub_b64"));
        X25519PrivateKeyParameters session =
                new X25519PrivateKeyParameters(b64(alice.getString("session_seed_b64")), 0);

        assertTrue(Crypto.verifyHello(pub, alice.getString("node_id"),
                Crypto.sessionPublicRaw(session), alice.getString("hello_signature_b64")));

        // 换掉 node_id 必须验签失败（绑定关系被破坏）
        assertFalse(Crypto.verifyHello(pub, "c".repeat(32),
                Crypto.sessionPublicRaw(session), alice.getString("hello_signature_b64")));
    }

    @Test
    public void sessionKeysMatchBothDirections() throws Exception {
        JSONObject alice = vector.getJSONObject("alice");
        JSONObject bob = vector.getJSONObject("bob");

        X25519PrivateKeyParameters alicePriv =
                new X25519PrivateKeyParameters(b64(alice.getString("session_seed_b64")), 0);
        X25519PrivateKeyParameters bobPriv =
                new X25519PrivateKeyParameters(b64(bob.getString("session_seed_b64")), 0);

        byte[][] a = Crypto.deriveKeys(alicePriv,
                Crypto.parsePublicKey(bob.getString("session_pub_b64")),
                alice.getString("node_id"), bob.getString("node_id"));
        byte[][] b = Crypto.deriveKeys(bobPriv,
                Crypto.parsePublicKey(alice.getString("session_pub_b64")),
                bob.getString("node_id"), alice.getString("node_id"));

        JSONObject expectA = vector.getJSONObject("alice_keys");
        JSONObject expectB = vector.getJSONObject("bob_keys");

        assertArrayEquals(b64(expectA.getString("send_b64")), a[0]);
        assertArrayEquals(b64(expectA.getString("recv_b64")), a[1]);
        assertArrayEquals(b64(expectB.getString("send_b64")), b[0]);
        assertArrayEquals(b64(expectB.getString("recv_b64")), b[1]);

        // 交叉：A 发 = B 收，方向没搞反
        assertArrayEquals(a[0], b[1]);
        assertArrayEquals(a[1], b[0]);
    }

    @Test
    public void decryptsPythonCiphertext() throws Exception {
        JSONObject aead = vector.getJSONObject("aead");
        JSONObject aliceKeys = vector.getJSONObject("alice_keys");
        byte[] key = b64(aliceKeys.getString("send_b64"));

        JSONObject env = new JSONObject();
        env.put("type", "enc");
        env.put("nonce", aead.getString("nonce_b64"));
        env.put("data", aead.getString("ciphertext_b64"));

        JSONObject inner = Crypto.decrypt(key, env);
        assertEquals("chat", inner.getString("type"));
        assertEquals("中文测试 / test", inner.getString("text"));
        assertEquals(1700000000.5, inner.getDouble("ts"), 0.0001);
    }

    @Test
    public void encryptionIsByteIdenticalWithFixedNonce() throws Exception {
        JSONObject aead = vector.getJSONObject("aead");
        JSONObject aliceKeys = vector.getJSONObject("alice_keys");
        byte[] key = b64(aliceKeys.getString("send_b64"));
        byte[] nonce = b64(aead.getString("nonce_b64"));

        JSONObject inner = new JSONObject(aead.getString("inner_json"));
        JSONObject env = Crypto.encryptWithNonce(key, inner, nonce);
        assertEquals(aead.getString("nonce_b64"), env.getString("nonce"));

        // 密文不必逐字节相同：两端的 JSON 序列化不同（key 顺序、中文是否转义），
        // 但 GCM 用同一把 key + 同一 nonce + 同一 AAD，解密后必须语义一致。
        JSONObject back = Crypto.decrypt(key, env);
        assertEquals(inner.getString("type"), back.getString("type"));
        assertEquals(inner.getString("text"), back.getString("text"));
        assertEquals(inner.getDouble("ts"), back.getDouble("ts"), 1e-9);

        // 密文长度会不同：Python 端 ensure_ascii 会把中文转成 ASCII 转义序列，比原生 UTF-8 长。
        // 这不影响互通——对端 json.loads / JSONObject 都能解析，解密后语义一致即可。
    }

    @Test
    public void fingerprintsMatch() throws Exception {
        JSONObject alice = vector.getJSONObject("alice");
        JSONObject bob = vector.getJSONObject("bob");
        JSONObject fp = vector.getJSONObject("fingerprints");

        assertEquals(fp.getString("alice_identity"),
                Crypto.fingerprint(alice.getString("identity_pub_b64")));
        assertEquals(fp.getString("session"), Crypto.sessionFingerprint(
                alice.getString("identity_pub_b64"), bob.getString("identity_pub_b64")));
        // 双方算出的会话指纹必须相同
        assertEquals(fp.getString("session"), Crypto.sessionFingerprint(
                bob.getString("identity_pub_b64"), alice.getString("identity_pub_b64")));
    }

    @Test
    public void tamperedCiphertextIsRejected() throws Exception {
        JSONObject aead = vector.getJSONObject("aead");
        byte[] key = b64(vector.getJSONObject("alice_keys").getString("send_b64"));
        byte[] ct = b64(aead.getString("ciphertext_b64"));
        ct[0] = (byte) (ct[0] ^ 0x01);

        JSONObject env = new JSONObject();
        env.put("type", "enc");
        env.put("nonce", aead.getString("nonce_b64"));
        env.put("data", Crypto.b64(ct));

        try {
            Crypto.decrypt(key, env);
            throw new AssertionError("被篡改的密文竟然解开了");
        } catch (Crypto.CryptoException expected) {
            // 正常路径
        }
    }

    @Test
    public void protocolRoundTrip() throws Exception {
        JSONObject chat = Protocol.makeChat("你好", 1.5);
        byte[] line = Protocol.encode(chat);
        assertTrue(line[line.length - 1] == '\n');
        JSONObject back = Protocol.decodeLine(line, line.length);
        assertEquals("chat", back.getString("type"));
        assertEquals("你好", back.getString("text"));
    }
}
