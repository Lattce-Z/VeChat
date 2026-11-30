"""TCP 传输层：只负责监听、接受连接、发起连接、关闭。

不再维护连接表、不再收发 hello、不再读业务数据——每条连接的生命周期
和全部状态都交给 core.session.Session。
"""

import os
import socket
import threading


class TcpPeer:
    def __init__(self, port, on_accept):
        self.port = port                 # 期望端口，None / 0 表示随便给一个
        self.on_accept = on_accept       # on_accept(conn, addr)，在 accept 线程里调用
        self._server = None
        self._stop_event = threading.Event()

    @staticmethod
    def _new_server():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows 上 SO_REUSEADDR 允许抢占已被占用的端口，会让「端口是否空闲」判断失效
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, True)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return s

    def start_listen(self, span=100):
        """开始监听；端口占用时自动往后顺延，返回实际端口。"""
        preferred = self.port if isinstance(self.port, int) and 0 < self.port <= 65535 else None
        candidates = range(preferred, min(preferred + span, 65536)) if preferred else [0]
        s = None
        for p in candidates:
            s = self._new_server()
            try:
                s.bind(('0.0.0.0', p))
            except OSError:
                s.close()
                s = None
                continue
            break

        if s is None:
            s = self._new_server()
            s.bind(('0.0.0.0', 0))

        self._server = s
        self.port = s.getsockname()[1]
        self._server.listen(5)
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port

    def _accept_loop(self):
        while not self._stop_event.is_set():
            try:
                conn, addr = self._server.accept()
            except OSError:
                return
            if self._stop_event.is_set():
                try:
                    conn.close()
                except OSError:
                    pass
                return
            try:
                self.on_accept(conn, addr)
            except Exception:
                # 上层回调不该拖垮 accept 线程
                try:
                    conn.close()
                except OSError:
                    pass

    def connect_to(self, host, port, timeout=3) -> socket.socket:
        conn = socket.create_connection((host, port), timeout=timeout)
        conn.settimeout(None)
        return conn

    def close(self):
        self._stop_event.set()
        if self._server:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
