import queue
import threading

from config import (DISCOVERY_PORT, DISCOVERY_PORT_SPAN, TCP_PORT,
                    BROADCAST_TARGETS, BROADCAST_PREFIX)
from core import pretocol
from core.tcp_peer import TcpPeer
from core.udp_discovery import UdpDiscovery


class PeerManager:
    def __init__(self, port=None, nickname="user", discovery_port=DISCOVERY_PORT, auto_connect=True):
        self.preferred_port = port if port else TCP_PORT   # 没指定就从 TCP_PORT 开始找空闲的
        self.port = None                # start() 之后才是真实端口
        self.nickname = nickname
        self.auto_connect = auto_connect
        self._discovery_port = discovery_port

        self.msg_queue = queue.Queue()
        self.event_queue = queue.Queue()

        self._lock = threading.Lock()
        self._peers = {}          # node_id -> {ip, tcp_port, nickname}
        self._node_conns = {}     # node_id -> conn，单发时按 node_id 找到那条 TCP
        self._hello_sent = set()  # 已经在这条连接上发过身份行，避免两端来回重发
        self._dialed = set()      # (ip, tcp_port)：已经主动拨过的地址，避免重复连接

        self.tcp = None
        self.udp = None

    def start(self):
        # 顺序有讲究：TCP 先绑到端口才知道自己的真实端口，UDP 广播才带得出去
        self.tcp = TcpPeer(
            self.preferred_port,
            on_message=self._on_message,
            on_hello=self._on_hello,
            on_close=self._on_conn_closed,
        )
        self.tcp.start_listen()
        self.port = self.tcp.port

        self.udp = UdpDiscovery(
            tcp_port=self.port,
            nickname=self.nickname,
            on_peer_found=self._on_peer_found,
            on_peer_lost=self._on_peer_lost,
            discovery_port=self._discovery_port,
            extra_targets=BROADCAST_TARGETS,
            subnet_prefix=BROADCAST_PREFIX,
            port_span=DISCOVERY_PORT_SPAN,
        )
        self.tcp.set_hello(pretocol.encode_hello(self.udp.node_id, self.nickname, self.port))
        try:
            self.udp.start()
            self.event_queue.put(("discovery_ready", self.udp.listen_port))
        except OSError as e:
            # 发现端口全被系统保留或安全软件拦死：不崩，退化成手动连接模式
            self.udp = None
            self.event_queue.put(("discovery_failed", str(e)))
        return self.port

    def stop(self):
        if self.udp:
            self.udp.stop()
        if self.tcp:
            self.tcp.close_all()

    def peer_list(self):
        """在线节点快照，供界面刷新用户列表。"""
        with self._lock:
            return [dict(p) for p in self._peers.values()]

    # ---------- 发现 / 掉线 ----------
    def _on_peer_found(self, ip, nickname, tcp_port, node_id):
        with self._lock:
            self._peers[node_id] = {
                "node_id": node_id,
                "ip": ip,
                "tcp_port": tcp_port,
                "nickname": nickname,
            }
        self.event_queue.put(("peer_found", ip, nickname, tcp_port, node_id))
        if self.auto_connect:
            self._maybe_connect(ip, tcp_port, node_id)

    def _on_peer_lost(self, ip, nickname, tcp_port, node_id):
        with self._lock:
            self._peers.pop(node_id, None)
            self._node_conns.pop(node_id, None)
            self._dialed.discard((ip, tcp_port))   # 允许对端重新上线后再次建链
        self.event_queue.put(("peer_lost", ip, nickname, tcp_port, node_id))

    # ---------- 建链 ----------
    def _maybe_connect(self, ip, tcp_port, node_id):
        """
        自动建链。两端都在广播，如果双方都主动连就会产生两条 TCP 连接、
        同一条消息收两遍，所以用 node_id 字典序决定谁拨号。
        """
        if self.udp is None:
            return
        if self.udp.node_id >= node_id:
            return
        if self.tcp.is_connected(ip, tcp_port):
            return
        with self._lock:
            key = (ip, tcp_port)
            if key in self._dialed:
                return
            self._dialed.add(key)
        threading.Thread(target=self._dial_worker, args=(ip, tcp_port, node_id),
                         daemon=True).start()

    def _dial_worker(self, ip, tcp_port, node_id):
        try:
            conn = self.tcp.connect_to(ip, tcp_port)
            with self._lock:
                self._node_conns[node_id] = conn
                self._hello_sent.add(conn)     # connect_to 里已经发过身份行
            self.event_queue.put(("connected", ip, tcp_port, node_id))
        except OSError as e:
            with self._lock:
                self._dialed.discard((ip, tcp_port))
            self.event_queue.put(("connect_failed", ip, tcp_port, str(e)))

    def _on_hello(self, conn, info, addr):
        """对端拨进来时会先发身份行，用它把 node_id 绑到这条连接。"""
        node_id = info.get("node_id")
        if not node_id:
            return
        with self._lock:
            need_reply = conn not in self._hello_sent
            if need_reply:
                self._hello_sent.add(conn)
            self._node_conns[node_id] = conn
            if node_id not in self._peers:
                self._peers[node_id] = {
                    "node_id": node_id,
                    "ip": addr[0],
                    "tcp_port": int(info.get("tcp_port") or 0),
                    "nickname": str(info.get("nickname", "unknown")),
                }
        if need_reply:
            # 被拨号的一方补发自己的身份行，否则主动拨号的那端不知道对面是谁
            self.tcp.send_hello(conn)

    def _on_conn_closed(self, conn):
        with self._lock:
            self._hello_sent.discard(conn)
            for node_id, c in list(self._node_conns.items()):
                if c is conn:
                    del self._node_conns[node_id]

    # ---------- 收发 ----------
    def _on_message(self, addr, text):
        self.msg_queue.put(f"{addr[0]}: {text}")

    def connect(self, host, port):
        """手动连接：界面里填 IP/端口时使用。"""
        return self.tcp.connect_to(host, port)

    def send(self, text: str, target_node_id: str = None):
        """
        target_node_id 为 None 时群发（发给所有已连接节点），
        否则只发给指定节点。返回成功送达的连接数。
        """
        msg = f"{self.nickname}: {text}"
        if target_node_id is None:
            return self.tcp.broadcast(msg)
        conn = self._conn_for_node(target_node_id)
        if conn is None:
            return 0
        return 1 if self.tcp.send_to(conn, msg) else 0

    def _conn_for_node(self, node_id):
        with self._lock:
            conn = self._node_conns.get(node_id)
            peer = self._peers.get(node_id)
        if conn is not None:
            return conn
        if peer is None:
            return None
        # 兜底：还没有握手记录时，按 IP 找同类连接
        for c, addr in self.tcp.conns().items():
            if addr[0] == peer["ip"]:
                return c
        return None

    def connected_count(self):
        return len(self.tcp.connections())

    def poll(self):
        msg = []
        while not self.msg_queue.empty():
            msg.append(self.msg_queue.get())
        return msg

    def poll_events(self):
        event = []
        while not self.event_queue.empty():
            event.append(self.event_queue.get())
        return event
