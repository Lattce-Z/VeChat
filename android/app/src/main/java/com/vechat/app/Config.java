package com.vechat.app;

/** 与桌面端 config.py 一一对应，改协议时两边必须同时改。 */
public final class Config {

    private Config() {}

    // ---------- 网络 ----------
    public static final int TCP_PORT = 5000;
    public static final String ENCODING = "UTF-8";
    public static final String DEFAULT_NICKNAME = "user";

    public static final int PROTOCOL_VERSION = 2;
    public static final long HELLO_TIMEOUT_MS = 5000L;

    // ---------- UDP 自动发现 ----------
    public static final int DISCOVERY_PORT = 5100;
    public static final int DISCOVERY_PORT_SPAN = 3;
    public static final int DISCOVERY_INTERVAL_MS = 3000;
    public static final long DISCOVERY_TIMEOUT_MS = 10000L;
    public static final int BROADCAST_PREFIX = 24;

    // ---------- 文件传输 ----------
    public static final int FILE_CHUNK_SIZE = 64 * 1024;
    public static final long MAX_FILE_SIZE = 2L * 1024 * 1024 * 1024L;
    public static final int MAX_FILENAME_LEN = 128;
    public static final int MAX_ACTIVE_INCOMING = 4;
    public static final long FILE_PROGRESS_INTERVAL_MS = 100L;

    // ---------- 本地配置 ----------
    public static final String SETTINGS_FILE = "settings.json";
    public static final String IDENTITY_FILE = "identity.json";
    public static final String RECV_DIR = "received_files";
}
