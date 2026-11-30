"""UDP 局域网发现：无状态的「发现传感器」。

只广播自己、解析别人的广播并回调 `on_peer_seen(node_id, ip, nickname, tcp_port)`。
节点表、在线/离线判定全部由 PeerManager 维护。
"""

import json
import socket
import threading


class UdpDiscovery:
    MAGIC = "VECHAT_DISCOVERY"

    def __init__(self, tcp_port, nickname, node_id, on_peer_seen,
                 discovery_port=5100, broadcast_interval=3,
                 extra_targets=None, subnet_prefix=24, port_span=3):
        self._tcp_port = tcp_port
        self._nickname = nickname
        self._node_id = node_id
        self._on_peer_seen = on_peer_seen
        self._discovery_port = discovery_port
        self._broadcast_interval = broadcast_interval
        self._extra_targets = list(extra_targets or [])
        self._subnet_prefix = subnet_prefix
        self._candidate_ports = [discovery_port + i for i in range(max(1, int(port_span)))]

        self.node_id = node_id
        self.listen_port = None        # start() 之后记录真正绑上的端口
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
        for target in (self._broadcast_loop, self._recv_loop):
            threading.Thread(target=target, daemon=True).start()

    def _bind_recv(self):
        """依次尝试候选端口。WinError 10013 常见于系统保留端口段或安全软件拦截。"""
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

    def _resolve_targets(self):
        """广播目标：255.255.255.255 之外补本机回环和各网卡定向广播。"""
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
        """按掩码前缀算网段广播地址，例如 192.168.1.20/24 → 192.168.1.255。"""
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
            "node_id": self._node_id,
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
        if not isinstance(node_id, str) or not node_id or node_id == self._node_id:
            return
        tcp_port = info.get("tcp_port")
        if not isinstance(tcp_port, int) or not 0 < tcp_port <= 65535:
            return
        nickname = str(info.get("nickname", "unknown"))
        self._on_peer_seen(node_id, addr[0], nickname, tcp_port)
