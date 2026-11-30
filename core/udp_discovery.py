import socket
import threading
import json
import time
import uuid


class UdpDiscovery:
    MAGIC = "VECHAT_DISCOVERY"

    def __init__(self, tcp_port, nickname, on_peer_found, on_peer_lost=None,
                 discovery_port=5100, broadcast_interval=3, peer_timeout=10,
                 extra_targets=None, subnet_prefix=24, port_span=3):
        self._tcp_port = tcp_port
        self._nickname = nickname
        self._on_peer_found = on_peer_found
        self._on_peer_lost = on_peer_lost
        self._discovery_port = discovery_port
        self._broadcast_interval = broadcast_interval
        self._peer_timeout = peer_timeout
        self._extra_targets = list(extra_targets or [])
        self._subnet_prefix = subnet_prefix
        self._candidate_ports = [discovery_port + i for i in range(max(1, int(port_span)))]

        self.node_id = uuid.uuid4().hex
        self.listen_port = None        # start() 之后记录真正绑上的端口
        self._peers = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._recv_sock = None
        self._send_sock = None
        self._targets = []

    def start(self):
        self._stop_event.clear()

        self._recv_sock, self.listen_port = self._bind_recv()

        self._send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._send_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        self._targets = self._resolve_targets()

        for target in (self._broadcast_loop, self._recv_loop, self._cleanup_loop):
            threading.Thread(target=target, daemon=True).start()

    def _bind_recv(self):
        """
        依次尝试候选端口。WinError 10013 是"以访问权限不允许的方式做了一个访问套接字的尝试"，
        常见于端口被系统保留（Hyper-V / WSL 段）或被安全软件拦截，换一个端口基本能绕过去。
        """
        errors = []
        for port in self._candidate_ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("", port))
            except OSError as e:
                errors.append(f"{port}: {e}")
                sock.close()
                continue
            sock.settimeout(1.0)
            return sock, port
        raise PermissionError(
            "UDP 发现端口全部不可用：" + "；".join(errors) +
            "。请检查安全软件拦截或系统保留端口段（netsh int ipv4 show excludedportrange protocol=udp）"
        )

    def stop(self):
        self._stop_event.set()
        for s in (self._recv_sock, self._send_sock):
            if s:
                try:
                    s.close()
                except OSError:
                    pass

    def peers(self):
        """返回当前已知节点列表，供界面显示在线用户。"""
        with self._lock:
            return [dict(p) for p in self._peers.values()]

    def _resolve_targets(self):
        """
        广播目标列表。255.255.255.255 只会从默认网卡发出，
        多网卡（VPN / VMware / Hyper-V）机器上容易漏发，所以补上：
        本机回环（同机双实例互相发现）+ 各网卡的定向广播（掩码前缀可配）。
        """
        targets = {"255.255.255.255", "127.0.0.1"}
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip.startswith("127."):
                    continue
                bcast = self._directed_broadcast(ip, self._subnet_prefix)
                if bcast:
                    targets.add(bcast)
        except OSError:
            pass
        for ip in self._extra_targets:
            targets.add(ip)
        return sorted(targets)

    @staticmethod
    def _directed_broadcast(ip, prefix):
        """按掩码前缀算出该网段的广播地址，例如 192.168.1.20/24 -> 192.168.1.255。"""
        if not 1 <= prefix <= 32:
            prefix = 24
        try:
            n = int.from_bytes(socket.inet_aton(ip), "big")
        except OSError:
            return None
        mask = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF
        bcast = n | (~mask & 0xFFFFFFFF)
        return socket.inet_ntoa(bcast.to_bytes(4, "big"))

    def _broadcast_loop(self):
        packet = json.dumps({
            "magic": self.MAGIC,
            "node_id": self.node_id,
            "nickname": self._nickname,
            "tcp_port": self._tcp_port,
        }).encode("utf-8")

        while not self._stop_event.is_set():
            for target in self._targets:
                for port in self._candidate_ports:
                    try:
                        self._send_sock.sendto(packet, (target, port))
                    except OSError:
                        pass
            self._stop_event.wait(self._broadcast_interval)

    def _recv_loop(self):
        while not self._stop_event.is_set():
            try:
                data, addr = self._recv_sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            self._handle_packet(data, addr)

    def _handle_packet(self, data, addr):
        try:
            info = json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        if not isinstance(info, dict):
            return

        if info.get("magic") != self.MAGIC:
            return
        node_id = info.get("node_id")
        if not node_id or node_id == self.node_id:
            return

        ip = addr[0]
        tcp_port = info.get("tcp_port")
        nickname = str(info.get("nickname", "unknown"))
        if not isinstance(tcp_port, int):
            return

        with self._lock:
            is_new = node_id not in self._peers
            if is_new:
                self._peers[node_id] = {
                    "node_id": node_id,
                    "ip": ip,
                    "tcp_port": tcp_port,
                    "nickname": nickname,
                    "last_seen": time.time(),
                }
            else:
                self._peers[node_id]["last_seen"] = time.time()

        if is_new:
            self._on_peer_found(ip, nickname, tcp_port, node_id)

    def _cleanup_loop(self):
        while not self._stop_event.wait(2.0):
            now = time.time()
            lost = []
            with self._lock:
                for node_id, peer in list(self._peers.items()):
                    if now - peer["last_seen"] > self._peer_timeout:
                        lost.append(dict(peer))
                        del self._peers[node_id]
            for peer in lost:
                if self._on_peer_lost:
                    self._on_peer_lost(peer["ip"], peer["nickname"],
                                       peer["tcp_port"], peer["node_id"])
