package com.vechat.app;

import org.json.JSONException;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;

/**
 * 线格式：每行一个 JSON 对象，UTF-8，以 \n 结尾。二进制一律 base64。
 *
 * <p>信封：
 * <pre>
 *   明文  {"type":"hello","version":2,"node_id","nickname","tcp_port","public_key","identity_key","signature"}
 *   密文  {"type":"enc","nonce","data"}
 * </pre>
 * enc 解密后的内部消息类型为 chat / file_begin / file_chunk / file_end / file_abort。
 */
public final class Protocol {

    private Protocol() {}

    public static final int MAX_LINE = 256 * 1024;

    public static final String ENVELOPE_HELLO = "hello";
    public static final String ENVELOPE_ENC = "enc";

    public static final String INNER_CHAT = "chat";
    public static final String INNER_FILE_BEGIN = "file_begin";
    public static final String INNER_FILE_CHUNK = "file_chunk";
    public static final String INNER_FILE_END = "file_end";
    public static final String INNER_FILE_ABORT = "file_abort";

    public static class ProtocolException extends Exception {
        public ProtocolException(String message) {
            super(message);
        }
    }

    /** 把一个信封编码成一行字节（含结尾 \n）。 */
    public static byte[] encode(JSONObject env) throws ProtocolException {
        if (env == null) throw new ProtocolException("envelope must be a JSON object");
        String type = env.optString("type", "");
        if (type.isEmpty()) throw new ProtocolException("envelope must have a string type");
        return (env.toString() + "\n").getBytes(StandardCharsets.UTF_8);
    }

    /** 把一行字节解析成信封。行超长 / 非 JSON / 缺 type 都抛异常。 */
    public static JSONObject decodeLine(byte[] line, int length) throws ProtocolException {
        if (line == null || length <= 0) throw new ProtocolException("empty line");
        if (length > MAX_LINE) throw new ProtocolException("line too long");
        try {
            String text = new String(line, 0, length, StandardCharsets.UTF_8).trim();
            if (text.isEmpty()) throw new ProtocolException("empty line");
            JSONObject data = new JSONObject(text);
            String type = data.optString("type", "");
            if (type.isEmpty()) throw new ProtocolException("envelope must have a string type");
            return data;
        } catch (ProtocolException e) {
            throw e;
        } catch (JSONException e) {
            throw new ProtocolException("invalid json: " + e.getMessage());
        }
    }

    // ---------- 信封构造 ----------

    public static JSONObject makeHello(String nodeId, String nickname, int tcpPort,
                                       String publicKeyB64, String identityKeyB64,
                                       String signatureB64) throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", ENVELOPE_HELLO);
            o.put("version", Config.PROTOCOL_VERSION);
            o.put("node_id", nodeId);
            o.put("nickname", nickname);
            o.put("tcp_port", tcpPort);
            o.put("public_key", publicKeyB64);
            o.put("identity_key", identityKeyB64);
            o.put("signature", signatureB64);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    // ---------- 内部消息 ----------

    public static JSONObject makeChat(String text, double ts) throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", INNER_CHAT);
            o.put("text", text);
            o.put("ts", ts);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    public static JSONObject makeFileBegin(String fileId, String name, long size)
            throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", INNER_FILE_BEGIN);
            o.put("file_id", fileId);
            o.put("name", name);
            o.put("size", size);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    public static JSONObject makeFileChunk(String fileId, int seq, String dataB64)
            throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", INNER_FILE_CHUNK);
            o.put("file_id", fileId);
            o.put("seq", seq);
            o.put("data", dataB64);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    public static JSONObject makeFileEnd(String fileId, String sha256Hex) throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", INNER_FILE_END);
            o.put("file_id", fileId);
            o.put("sha256", sha256Hex);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    public static JSONObject makeFileAbort(String fileId, String reason) throws ProtocolException {
        try {
            JSONObject o = new JSONObject();
            o.put("type", INNER_FILE_ABORT);
            o.put("file_id", fileId);
            o.put("reason", reason);
            return o;
        } catch (JSONException e) {
            throw new ProtocolException(e.getMessage());
        }
    }

    // ---------- 文件名净化（对应 core/files.py 的 sanitize_filename） ----------

    public static String sanitizeFilename(String name) {
        if (name == null) return "file";
        String base = name.replace('\\', '/');
        int slash = base.lastIndexOf('/');
        if (slash >= 0) base = base.substring(slash + 1);

        StringBuilder sb = new StringBuilder(base.length());
        for (int i = 0; i < base.length(); i++) {
            char c = base.charAt(i);
            if (c < 0x20 || c == '<' || c == '>' || c == ':' || c == '"'
                    || c == '/' || c == '\\' || c == '|' || c == '?' || c == '*') {
                sb.append('_');
            } else {
                sb.append(c);
            }
        }
        String cleaned = sb.toString().trim();
        if (cleaned.isEmpty() || cleaned.equals(".") || cleaned.equals("..")) cleaned = "file";
        if (cleaned.length() > Config.MAX_FILENAME_LEN) {
            int dot = cleaned.lastIndexOf('.');
            String ext = (dot > 0 && cleaned.length() - dot <= 10) ? cleaned.substring(dot) : "";
            cleaned = cleaned.substring(0, Math.max(1, Config.MAX_FILENAME_LEN - ext.length())) + ext;
        }
        return cleaned;
    }
}
