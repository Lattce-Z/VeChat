package com.vechat.app;

import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.SecureRandom;
import java.util.UUID;

/**
 * 长期身份：每个昵称一份 Ed25519 密钥 + 稳定 node_id，保存到 identity.json。
 *
 * <p>文件结构与桌面端一致：
 * <pre>{"profiles":{"alice":{"node_id":"&lt;32 hex&gt;","seed":"&lt;base64 32B&gt;"}}}</pre>
 * 读不到 / 损坏 / 单条不合法时就重建该昵称的身份，不打断启动。
 */
public final class Identity {

    public static final class Ident {
        public final String profile;
        public final String nodeId;
        public final Ed25519PrivateKeyParameters privateKey;
        public final String publicKeyB64;

        Ident(String profile, String nodeId, Ed25519PrivateKeyParameters privateKey) {
            this.profile = profile;
            this.nodeId = nodeId;
            this.privateKey = privateKey;
            this.publicKeyB64 = Crypto.identityPublicB64(privateKey);
        }
    }

    private static final SecureRandom RNG = new SecureRandom();

    private Identity() {}

    public static Ident load(File dir, String profile) {
        String name = (profile == null || profile.trim().isEmpty()) ? "user" : profile.trim();
        File file = new File(dir, Config.IDENTITY_FILE);

        JSONObject data = readJson(file);
        JSONObject profiles = data.optJSONObject("profiles");
        if (profiles == null) profiles = new JSONObject();

        Ident existing = decode(profiles.optJSONObject(name), name);
        if (existing != null) return existing;

        byte[] seed = new byte[32];
        RNG.nextBytes(seed);
        String nodeId = UUID.randomUUID().toString().replace("-", "");
        try {
            Ed25519PrivateKeyParameters key = Crypto.identityFromSeed(seed);
            JSONObject entry = new JSONObject();
            entry.put("node_id", nodeId);
            entry.put("seed", Crypto.b64(seed));
            profiles.put(name, entry);
            data.put("profiles", profiles);
            writeJson(file, data);   // 写失败也不影响本次运行
            return new Ident(name, nodeId, key);
        } catch (Exception e) {
            // 理论上走不到；真走到了就退化成内存身份
            return new Ident(name, nodeId, Crypto.generateIdentity());
        }
    }

    private static Ident decode(JSONObject entry, String profile) {
        if (entry == null) return null;
        String nodeId = entry.optString("node_id", "");
        String seedB64 = entry.optString("seed", "");
        if (nodeId.isEmpty() || seedB64.isEmpty()) return null;
        try {
            byte[] seed = Crypto.unb64Strict(seedB64, "identity seed");
            if (seed.length != 32) return null;
            return new Ident(profile, nodeId, Crypto.identityFromSeed(seed));
        } catch (Crypto.CryptoException e) {
            return null;
        }
    }

    private static JSONObject readJson(File file) {
        try {
            if (!file.exists()) return new JSONObject();
            String text = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
            return new JSONObject(text);
        } catch (Exception e) {
            return new JSONObject();
        }
    }

    private static void writeJson(File file, JSONObject data) {
        try {
            File parent = file.getParentFile();
            if (parent != null && !parent.exists()) parent.mkdirs();
            File tmp = new File(file.getAbsolutePath() + ".tmp");
            try (FileOutputStream out = new FileOutputStream(tmp)) {
                out.write(data.toString(2).getBytes(StandardCharsets.UTF_8));
                out.write('\n');
                out.flush();
                out.getFD().sync();
            }
            // 不用 delete + rename：某些 ROM 上会留下半截文件，下次读失败就重建身份，
            // 表现就是同一昵称在对方列表里变成好几个重复账号（node_id 每次都变）。
            Files.move(tmp.toPath(), file.toPath(),
                    StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            // 写完立刻回读校验：读不回来就说明文件没落盘，下次启动会重建身份
            String text = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
            if (new JSONObject(text).optJSONObject("profiles") == null) {
                throw new IOException("identity readback failed");
            }
        } catch (Exception ignored) {
        }
    }
}
