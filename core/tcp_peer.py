import socket
import threading
from config import ENCODING
from core import pretocol


import os
import socket
import threading
from config import ENCODING
from core import pretocol


class TcpPeer:
    def __init__(self, port, on_message, on_hello=None, on_close=None, hello_line=None):
        self.port = port                       # 期望端口，None 表示随便给一个
        self.on_message = on_message
        self.on_hello = on_hello
        self.on_close = on_close
        self._hello_line = hello_line          # 拨号成功后立刻发一次，用于绑定 node_id

        self._server = None
        self._conns = {}                       # conn -> addr
        self._lock = threading.RLock()
        self._stop_event = threading.Event()

    def set_hello(self, line: str):
        self._hello_line = line

    @staticmethod
    def _new_server():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows 上 SO_REUSEADDR 允许抢占已被占用的端口，会让"端口是否空闲"判断失效
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, True)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return s

    def start_listen(self, span=100):# 开始监听连接请求，端口占用时自动往后找
        preferred = self.port if isinstance(self.port, int) and 0 < self.port <= 65535 else None
        candidates = range(preferred, min(preferred + span, 65536)) if preferred else [0]
        for p in candidates:
            s = self._new_server()
            try:
                s.bind(('0.0.0.0', p))
            except OSError:
                s.close()
                continue
            self._server = s
            self.port = s.getsockname()[1]
            break
        else:
            s = self._new_server()
            s.bind(('0.0.0.0', 0))
            self._server = s
            self.port = s.getsockname()[1]

        self._server.listen(5)
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port


    def _accept_loop(self):# 获取新连接
        while not self._stop_event.is_set():
            try:
                conn, addr = self._server.accept()
            except OSError:
                return
            self._register(conn, addr)
            threading.Thread(target=self._recv_loop, args=(conn, addr), daemon=True).start()

    def _register(self, conn, addr):
        with self._lock:
            self._conns[conn] = addr

    def _unregister(self, conn):
        """先出表再关闭，避免重复 close / remove 触发 ValueError。"""
        with self._lock:
            existed = self._conns.pop(conn, None) is not None
        try:
            conn.close()
        except OSError:
            pass
        if existed and self.on_close:
            self.on_close(conn)

    def _recv_loop(self, conn, addr):# 自已建立连接中获取消息
        try:
            f = conn.makefile("r", encoding=ENCODING, errors="replace")
            for line in f:
                line = line.rstrip("\n")
                if not line:
                    continue
                hello = pretocol.parse_hello(line)
                if hello is not None:
                    if self.on_hello:
                        self.on_hello(conn, hello, addr)
                    continue
                self.on_message(addr, line)
        except (OSError, ValueError):
            pass
        finally:
            self._unregister(conn)

    def connect_to(self, host, port, timeout=3):# 发起建立连接
        conn = socket.create_connection((host, port), timeout=timeout)
        conn.settimeout(None)
        if self._hello_line:
            conn.sendall(pretocol.encode(self._hello_line))
        self._register(conn, (host, port))
        threading.Thread(target=self._recv_loop, args=(conn, (host, port)), daemon=True).start()
        return conn

    def send_hello(self, conn):
        """补发一次身份行（被拨号方用它把自己的 node_id 告诉对方）。"""
        if not self._hello_line:
            return False
        try:
            conn.sendall(pretocol.encode(self._hello_line))
            return True
        except OSError:
            self._unregister(conn)
            return False

    def is_connected(self, host, port):
        with self._lock:
            return (host, port) in self._conns.values()

    def connections(self):
        with self._lock:
            return list(self._conns.values())

    def conns(self):
        """conn -> addr 快照，供上层按地址找连接。"""
        with self._lock:
            return dict(self._conns)

    def send_to(self, conn, msg: str):
        try:
            conn.sendall(pretocol.encode(msg))
            return True
        except OSError:
            self._unregister(conn)
            return False

    def broadcast(self, msg: str):
        # 锁内只取快照，sendall 放锁外；否则发送失败时 _unregister 重入同一把锁会死锁
        with self._lock:
            conns = list(self._conns.keys())
        ok = 0
        for conn in conns:
            if self.send_to(conn, msg):
                ok += 1
        return ok

    def close(self, conn):# 关闭连接
        self._unregister(conn)

    def close_all(self):
        self._stop_event.set()
        with self._lock:
            conns = list(self._conns.keys())
            self._conns.clear()
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass
        if self._server:
            try:
                self._server.close()
            except OSError:
                pass
