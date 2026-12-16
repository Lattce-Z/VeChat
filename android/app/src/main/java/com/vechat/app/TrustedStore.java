package com.vechat.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * 通讯录（好友/信任列表）：握手成功过的人自动进来，用户长按可删。
 *
 * <p>用 SharedPreferences 存一段 JSON，不引数据库——条目量是"局域网里的几台机器"，
 * 而且删改都只发生在主线程。
 */
final class TrustedStore {

    private static final String PREF = "vechat_contacts";
    private static final String KEY_LIST = "list";

    private TrustedStore() {}

    static final class Contact {
        final String nodeId;
        String nickname;
        String ip;
        int port;
        long lastTs;

        Contact(String nodeId, String nickname, String ip, int port, long lastTs) {
            this.nodeId = nodeId;
            this.nickname = nickname == null ? "" : nickname;
            this.ip = ip == null ? "" : ip;
            this.port = port;
            this.lastTs = lastTs;
        }

        String displayName() {
            return nickname.isEmpty() ? ip : nickname;
        }
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREF, Context.MODE_PRIVATE);
    }

    static List<Contact> load(Context c) {
        List<Contact> out = new ArrayList<>();
        String raw = prefs(c).getString(KEY_LIST, "");
        if (raw == null || raw.isEmpty()) return out;
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                String nodeId = o.optString("node_id", "");
                if (nodeId.isEmpty()) continue;
                out.add(new Contact(nodeId, o.optString("nickname", ""),
                        o.optString("ip", ""), o.optInt("port", Config.TCP_PORT),
                        (long) o.optDouble("last_ts", 0)));
            }
        } catch (Exception ignored) {
            // 存坏了就当空的，不影响连
        }
        return out;
    }

    private static void save(Context c, List<Contact> list) {
        JSONArray arr = new JSONArray();
        for (Contact ct : list) {
            JSONObject o = new JSONObject();
            try {
                o.put("node_id", ct.nodeId);
                o.put("nickname", ct.nickname);
                o.put("ip", ct.ip);
                o.put("port", ct.port);
                o.put("last_ts", (double) ct.lastTs);
            } catch (Exception e) {
                continue;
            }
            arr.put(o);
        }
        prefs(c).edit().putString(KEY_LIST, arr.toString()).apply();
    }

    /** 有就更新，没有就加；同一 node_id 只留一条。 */
    static void upsert(Context c, String nodeId, String nickname, String ip, int port) {
        if (nodeId == null || nodeId.isEmpty()) return;
        List<Contact> list = load(c);
        for (Contact ct : list) {
            if (ct.nodeId.equals(nodeId)) {
                ct.nickname = nickname == null ? ct.nickname : nickname;
                ct.ip = ip == null ? ct.ip : ip;
                ct.port = port;
                ct.lastTs = System.currentTimeMillis();
                save(c, list);
                return;
            }
        }
        list.add(new Contact(nodeId, nickname, ip, port, System.currentTimeMillis()));
        save(c, list);
    }

    static boolean has(Context c, String nodeId) {
        for (Contact ct : load(c)) {
            if (ct.nodeId.equals(nodeId)) return true;
        }
        return false;
    }

    static void remove(Context c, String nodeId) {
        List<Contact> list = load(c);
        for (int i = 0; i < list.size(); i++) {
            if (list.get(i).nodeId.equals(nodeId)) {
                list.remove(i);
                save(c, list);
                return;
            }
        }
    }
}
