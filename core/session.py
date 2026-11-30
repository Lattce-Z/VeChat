"""会话层：一条 TCP 连接及其全部状态（握手、加密、聊天、文件收发）。

重复记账的根源是「连接表 + 已发 hello 表 + 已拨号表」三套字典互相对不上，
这里把它们统一收进 Session：一条连接只有一个对象、一套密钥、一个接收线程。

线程模型：
- 接收线程：`makefile("rb")` + `readline(MAX_LINE + 1)`，解析后分派；
- 发送：聊天和文件块共用一把 `send_lock`，锁只覆盖单次 `sendall`，可交错；
- 所有回调都在网络线程里执行，上层只允许往队列里塞事件，禁止碰 Tk。
"""

import base64
import hashlib
import os
import socket
import threading
import time
import uuid
from pathlib import Path

from cryptography.exceptions import InvalidTag

from config import (FILE_CHUNK_SIZE, FILE_PROGRESS_INTERVAL, FILE_RECV_DIR,
                    HELLO_TIMEOUT, MAX_ACTIVE_INCOMING, MAX_FILE_SIZE,
                    PROTOCOL_VERSION, app_dir)
from core import crypto, protocol
from core.files import IncomingFile, create_receive_file, sanitize_filename


class SessionClosed(Exception):
    """会话已关闭 / 发送失败。"""


class Session:
    def __init__(self, conn, addr, self_node_id, self_nickname, self_tcp_port,
                 is_dialer, identity_priv, identity_pub_b64,
                 on_ready=None, on_chat=None, on_file_begin=None,
                 on_file_progress=None, on_file_complete=None, on_closed=None):
        self.conn = conn
        self.addr = addr
        self.self_node_id = self_node_id
        self.self_nickname = self_nickname
        self.self_tcp_port = self_tcp_port
        self.is_dialer = is_dialer
        self.identity_priv = identity_priv
        self.identity_pub_b64 = identity_pub_b64

        self.on_ready = on_ready
        self.on_chat = on_chat
        self.on_file_begin = on_file_begin
        self.on_file_progress = on_file_progress
        self.on_file_complete = on_file_complete
        self.on_closed = on_closed

        # 每个会话一对临时密钥，不持久化
        self.private_key = crypto.generate_keypair()
        self.public_key_b64 = crypto.public_key_b64(self.private_key)

        # 握手后才有的对端信息
        self.node_id = None
        self.nickname = None
        self.peer_tcp_port = 0
        self.peer_public_key = None
        self.peer_identity_pub = None
        self.peer_identity_b64 = ""
        self.send_key = None
        self.recv_key = None
        self.fingerprint = None          # 双方身份公钥算出的会话指纹（两端相同）
        self.identity_fingerprint = ""   # 对端身份公钥指纹（用于 TOFU）

        self.send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._files_lock = threading.Lock()
        self._hello_sent = False
        self._ready = False
        self._closed = False
        self.close_reason = ""
        self._hello_timer = None
        self._incoming = {}          # file_id -> IncomingFile

        self._recv_dir = app_dir() / FILE_RECV_DIR

    # ---------- 状态 ----------
    @property
    def ready(self) -> bool:
        return self._ready and not self._closed

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def peer_label(self) -> str:
        return self.nickname or (self.addr[0] if self.addr else "unknown")

    # ---------- 生命周期 ----------
    def start(self):
        threading.Thread(target=self._recv_loop, daemon=True).start()
        self._hello_timer = threading.Timer(HELLO_TIMEOUT, self._on_hello_timeout)
        self._hello_timer.daemon = True
        self._hello_timer.start()
        if self.is_dialer:
            self.send_hello_if_needed()

    def _on_hello_timeout(self):
        if not self._ready:
            self.close("handshake failed: timeout")

    def close(self, reason="closed"):
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self.close_reason = reason
            timer, self._hello_timer = self._hello_timer, None
        if timer:
            timer.cancel()
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.conn.close()
        except OSError:
            pass

        self._abort_all_incoming("connection closed")

        if self.on_closed:
            try:
                self.on_closed(self, reason)
            except Exception:
                pass

    # ---------- 发送 ----------
    def send_hello_if_needed(self) -> bool:
        with self.send_lock:
            if self._closed or self._hello_sent:
                return False
            session_pub_raw = self.private_key.public_key().public_bytes_raw()
            signature = crypto.sign_hello(self.identity_priv, self.self_node_id,
                                          session_pub_raw)
            data = protocol.encode(protocol.make_hello(
                self.self_node_id, self.self_nickname, self.self_tcp_port,
                self.public_key_b64, self.identity_pub_b64, signature))
            self._hello_sent = True
            try:
                self.conn.sendall(data)
            except OSError:
                failed = True
            else:
                failed = False
        if failed:
            self.close("send failed: hello")
            return False
        return True

    def send_encrypted(self, inner: dict) -> bool:
        """加密并发送一条内部消息；失败返回 False（并关闭会话）。"""
        if not self.ready:
            return False
        try:
            env = crypto.encrypt(self.send_key, inner)
            data = protocol.encode(env)
        except Exception:
            return False

        with self.send_lock:
            if self._closed:
                return False
            try:
                self.conn.sendall(data)
            except OSError:
                failed = True
            else:
                failed = False
        if failed:
            self.close("send failed")
            return False
        return True

    def send_file(self, path, progress_cb=None):
        """把本地文件分块发给对端，返回 (file_id, name, size)。失败抛 SessionClosed。"""
        path = Path(path)
        size = path.stat().st_size
        file_id = uuid.uuid4().hex
        name = sanitize_filename(path.name)

        if not self.send_encrypted(protocol.make_file_begin(file_id, name, size)):
            raise SessionClosed("会话未就绪，无法发送文件")

        hasher = hashlib.sha256()
        sent = 0
        seq = 0
        last_emit = 0.0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(FILE_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                payload = base64.b64encode(chunk).decode("ascii")
                if not self.send_encrypted(protocol.make_file_chunk(file_id, seq, payload)):
                    raise SessionClosed("发送中断，连接已断开")
                sent += len(chunk)
                seq += 1
                now = time.monotonic()
                if progress_cb and now - last_emit >= FILE_PROGRESS_INTERVAL:
                    last_emit = now
                    progress_cb(file_id, name, sent, size)

        if not self.send_encrypted(protocol.make_file_end(file_id, hasher.hexdigest())):
            raise SessionClosed("发送中断，连接已断开")
        return file_id, name, size

    # ---------- 接收 ----------
    def _recv_loop(self):
        fh = None
        try:
            fh = self.conn.makefile("rb")
            while not self._closed:
                line = fh.readline(protocol.MAX_LINE + 1)
                if not line:
                    self.close("connection closed by peer")
                    break
                if len(line) > protocol.MAX_LINE:
                    self.close("protocol error: line too long")
                    break
                try:
                    env = protocol.decode_line(line)
                except protocol.ProtocolError:
                    self.close("protocol error: invalid message")
                    break

                if not self._ready:
                    if env.get("type") != protocol.ENVELOPE_HELLO:
                        self.close("handshake failed: expected hello")
                        break
                    if not self._on_hello(env):
                        self.close("handshake failed")
                        break
                    continue

                if env.get("type") != protocol.ENVELOPE_ENC:
                    self.close("protocol error: expected encrypted message")
                    break
                try:
                    inner = crypto.decrypt(self.recv_key, env)
                except (InvalidTag, crypto.CryptoError):
                    self.close("decrypt failed")
                    break
                self._dispatch(inner)
        except (OSError, ValueError):
            self.close("connection error")
        finally:
            if fh is not None:
                try:
                    fh.close()
                except (OSError, ValueError):
                    pass
            self.close("connection closed")

    def _on_hello(self, env: dict) -> bool:
        if env.get("version") != PROTOCOL_VERSION:
            return False
        node_id = env.get("node_id")
        if not isinstance(node_id, str) or not node_id or node_id == self.self_node_id:
            return False
        nickname = env.get("nickname")
        if not isinstance(nickname, str) or not nickname:
            return False
        tcp_port = env.get("tcp_port")
        if not isinstance(tcp_port, int) or not 0 < tcp_port <= 65535:
            return False
        try:
            peer_identity = crypto.parse_identity_key(env.get("identity_key"))
            peer_pub = crypto.parse_public_key(env.get("public_key"))
        except crypto.CryptoError:
            return False
        if not crypto.verify_hello(peer_identity, node_id,
                                   peer_pub.public_bytes_raw(), env.get("signature")):
            return False
        try:
            send_key, recv_key = crypto.derive_keys(
                self.private_key, peer_pub, self.self_node_id, node_id)
        except crypto.CryptoError:
            return False

        self.node_id = node_id
        self.nickname = nickname
        self.peer_tcp_port = tcp_port
        self.peer_public_key = peer_pub
        self.peer_identity_pub = peer_identity
        self.peer_identity_b64 = env.get("identity_key")
        self.send_key = send_key
        self.recv_key = recv_key
        self.fingerprint = crypto.session_fingerprint(self.identity_pub_b64,
                                                      self.peer_identity_b64)
        self.identity_fingerprint = crypto.identity_fingerprint(peer_identity)

        # 被拨号方在这里补发自己的 hello；拨号方早已发过，直接跳过
        self.send_hello_if_needed()
        if self._closed:
            return False

        with self._state_lock:
            timer, self._hello_timer = self._hello_timer, None
            self._ready = True
        if timer:
            timer.cancel()

        if self.on_ready:
            try:
                self.on_ready(self)
            except Exception:
                pass
        return True

    # ---------- 内部分派 ----------
    def _dispatch(self, inner: dict):
        kind = inner.get("type")
        if kind == protocol.INNER_CHAT:
            text = inner.get("text")
            if not isinstance(text, str):
                return
            ts = inner.get("ts")
            if not isinstance(ts, (int, float)):
                ts = time.time()
            if self.on_chat:
                try:
                    self.on_chat(self, text, float(ts))
                except Exception:
                    pass
        elif kind == protocol.INNER_FILE_BEGIN:
            self._on_file_begin(inner)
        elif kind == protocol.INNER_FILE_CHUNK:
            self._on_file_chunk(inner)
        elif kind == protocol.INNER_FILE_END:
            self._on_file_end(inner)
        elif kind == protocol.INNER_FILE_ABORT:
            self._on_file_abort(inner)

    # ---------- 文件接收 ----------
    def _on_file_begin(self, inner):
        file_id = inner.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return
        name = inner.get("name")
        size = inner.get("size")

        def reject(reason):
            self._abort_peer(file_id, reason)
            self._notify_file_complete(file_id, name if isinstance(name, str) else "?",
                                       "", False, reason)

        if not isinstance(name, str) or not name:
            reject("文件名不合法")
            return
        if not isinstance(size, int) or size < 0:
            reject("文件大小不合法")
            return
        if size > MAX_FILE_SIZE:
            reject(f"文件超过上限 {MAX_FILE_SIZE} 字节")
            return
        with self._files_lock:
            if file_id in self._incoming:
                reject("重复的 file_id")
                return
            if len(self._incoming) >= MAX_ACTIVE_INCOMING:
                reject("同时接收的文件过多")
                return

        try:
            handle, final_path, part_path, safe_name = create_receive_file(
                self._recv_dir, name)
        except OSError as exc:
            reject(f"无法写入接收目录：{exc}")
            return

        rec = IncomingFile(file_id=file_id, name=safe_name, size=size,
                           final_path=final_path, part_path=part_path, handle=handle)
        with self._files_lock:
            self._incoming[file_id] = rec

        if self.on_file_begin:
            try:
                self.on_file_begin(self, file_id, safe_name, size)
            except Exception:
                pass

    def _on_file_chunk(self, inner):
        file_id = inner.get("file_id")
        if not isinstance(file_id, str):
            return
        with self._files_lock:
            rec = self._incoming.get(file_id)
        if rec is None:
            self._abort_peer(file_id, "unknown file_id")
            return

        seq = inner.get("seq")
        if not isinstance(seq, int) or seq != rec.next_seq:
            self._fail_incoming(rec, "文件块顺序错误")
            return
        try:
            raw = base64.b64decode(inner.get("data", ""), validate=True)
        except (ValueError, TypeError):
            self._fail_incoming(rec, "文件块编码错误")
            return
        if rec.received + len(raw) > rec.size:
            self._fail_incoming(rec, "超出声明的文件大小")
            return
        try:
            rec.handle.write(raw)
        except OSError as exc:
            self._fail_incoming(rec, f"写入失败：{exc}")
            return

        rec.received += len(raw)
        rec.next_seq += 1
        rec.hasher.update(raw)

        now = time.monotonic()
        if (self.on_file_progress and rec.size > 0
                and now - rec.last_progress >= FILE_PROGRESS_INTERVAL):
            rec.last_progress = now
            try:
                self.on_file_progress(self, file_id, rec.name, rec.received, rec.size)
            except Exception:
                pass

    def _on_file_end(self, inner):
        file_id = inner.get("file_id")
        if not isinstance(file_id, str):
            return
        with self._files_lock:
            rec = self._incoming.get(file_id)
        if rec is None:
            return

        sha = inner.get("sha256")
        if (not isinstance(sha, str) or rec.received != rec.size
                or rec.hasher.hexdigest() != sha.lower()):
            self._fail_incoming(rec, "文件校验失败（大小或哈希不一致）")
            return

        with self._files_lock:
            self._incoming.pop(file_id, None)
        try:
            rec.handle.close()
        except OSError:
            pass
        rec.handle = None
        try:
            os.replace(rec.part_path, rec.final_path)
        except OSError as exc:
            rec.abort()
            self._notify_file_complete(file_id, rec.name, "", False, f"重命名失败：{exc}")
            return

        if self.on_file_progress:
            try:
                self.on_file_progress(self, file_id, rec.name, rec.size, rec.size)
            except Exception:
                pass
        self._notify_file_complete(file_id, rec.name, str(rec.final_path), True, "")

    def _on_file_abort(self, inner):
        file_id = inner.get("file_id")
        reason = inner.get("reason") or "对方中止了传输"
        if not isinstance(file_id, str):
            return
        with self._files_lock:
            rec = self._incoming.pop(file_id, None)
        if rec is None:
            return
        rec.abort()
        self._notify_file_complete(file_id, rec.name, "", False, str(reason))

    def _fail_incoming(self, rec, reason):
        with self._files_lock:
            self._incoming.pop(rec.file_id, None)
        rec.abort()
        self._abort_peer(rec.file_id, reason)
        self._notify_file_complete(rec.file_id, rec.name, "", False, reason)

    def _abort_all_incoming(self, reason):
        with self._files_lock:
            records = list(self._incoming.values())
            self._incoming.clear()
        for rec in records:
            rec.abort()
            self._notify_file_complete(rec.file_id, rec.name, "", False, reason)

    def _abort_peer(self, file_id: str, reason: str):
        if self.ready:
            self.send_encrypted(protocol.make_file_abort(file_id, reason))

    def _notify_file_complete(self, file_id, name, path, ok, error):
        if self.on_file_complete:
            try:
                self.on_file_complete(self, file_id, name, path, ok, error)
            except Exception:
                pass
