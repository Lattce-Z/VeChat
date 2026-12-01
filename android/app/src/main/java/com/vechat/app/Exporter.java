package com.vechat.app;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.webkit.MimeTypeMap;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * 把收到的文件"发布"到系统可见的公共目录。
 *
 * <p>为什么必须这么干：应用私有目录 /data/data/... 在没 root 的手机上只能用
 * 文件管理器"复制"，用户基本没法用。走 MediaStore 写进 下载/VeChat 之后，
 * 系统"文件"App、相册、第三方应用都能直接访问。
 *
 * <p>API 29 起分区存储（Scoped Storage）不允许直接写公共目录，必须走 MediaStore；
 * API 26–28 仍可直接写 Environment.DIRECTORY_DOWNLOADS，但需要存储权限。
 */
public final class Exporter {

    public static final String SUB_DIR = "VeChat";

    private Exporter() {}

    /** 返回给用户看的保存位置，例如 "下载/VeChat/photo.jpg"。 */
    public static String publish(Context context, File source, String displayName) throws IOException {
        String name = Protocol.sanitizeFilename(displayName);
        String mime = guessMime(name);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            return publishViaMediaStore(context, source, name, mime);
        }
        return publishLegacy(source, name);
    }

    private static String publishViaMediaStore(Context context, File source,
                                               String name, String mime) throws IOException {
        ContentResolver resolver = context.getContentResolver();
        ContentValues values = new ContentValues();
        values.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
        values.put(MediaStore.MediaColumns.MIME_TYPE, mime);
        values.put(MediaStore.MediaColumns.RELATIVE_PATH,
                Environment.DIRECTORY_DOWNLOADS + File.separator + SUB_DIR);
        values.put(MediaStore.MediaColumns.IS_PENDING, 1);

        Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
        if (uri == null) throw new IOException("MediaStore 拒绝了写入请求");

        try (InputStream in = new FileInputStream(source);
             OutputStream out = resolver.openOutputStream(uri)) {
            if (out == null) throw new IOException("无法打开目标文件");
            copy(in, out);
        } catch (IOException e) {
            resolver.delete(uri, null, null);
            throw e;
        }

        ContentValues done = new ContentValues();
        done.put(MediaStore.MediaColumns.IS_PENDING, 0);
        resolver.update(uri, done, null, null);
        return Environment.DIRECTORY_DOWNLOADS + "/" + SUB_DIR + "/" + name;
    }

    @SuppressWarnings("deprecation")
    private static String publishLegacy(File source, String name) throws IOException {
        File dir = new File(Environment.getExternalStoragePublicDirectory(
                Environment.DIRECTORY_DOWNLOADS), SUB_DIR);
        if (!dir.exists() && !dir.mkdirs()) throw new IOException("无法创建下载目录");
        File target = unique(dir, name);
        try (InputStream in = new FileInputStream(source);
             OutputStream out = new java.io.FileOutputStream(target)) {
            copy(in, out);
        }
        return "下载/" + SUB_DIR + "/" + target.getName();
    }

    private static File unique(File dir, String name) {
        File target = new File(dir, name);
        if (!target.exists()) return target;
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        String ext = dot > 0 ? name.substring(dot) : "";
        for (int i = 1; i < 1000; i++) {
            target = new File(dir, stem + " (" + i + ")" + ext);
            if (!target.exists()) return target;
        }
        return new File(dir, System.currentTimeMillis() + "-" + name);
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        out.flush();
    }

    private static String guessMime(String name) {
        int dot = name.lastIndexOf('.');
        if (dot > 0) {
            String ext = name.substring(dot + 1).toLowerCase();
            String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
            if (mime != null) return mime;
        }
        return "application/octet-stream";
    }
}
