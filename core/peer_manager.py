"""PeerManager：唯一的数据源与事件源。

- 只维护一张节点表 `_peers`、一张会话表 `_sessions`；
- 自动发现只负责「看到谁」，出站连接必须由用户触发，入站连接自动接受；
- 所有网络/文件线程只往 `event_queue` 里塞 dict，UI 线程轮询消费。

事件（全部 dict，`type` 字段区分）：
    discovery_ready / discovery_failed / peer_found / peer_updated / peer_lost
    connecting / connected / connect_failed / handshake_failed / disconnected
    message / file_begin / file_progress / file_complete
"""

import queue
import stat
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from config import (BROADCAST_PREFIX, BROADCAST_TARGETS, DISCOVERY_PORT,
                    DISCOVERY_PORT_SPAN, DISCOVERY_TIMEOUT, MAX_FILE_SIZE,
                    TCP_PORT)
from core import crypto, identity as identity_mod, protocol, settings
from core.files import sanitize_filename
from core.session import Session, SessionClosed
from core.tcp_peer import TcpPeer
from core.udp_discovery import UdpDiscovery


@dataclass
class PeerRecord:
    node_id: str
    nickname: str
    ip: str
    tcp_port: int
    last_seen: float
    online: bool = True
    trusted: bool = False       # 是否已通过 TOFU / 用户确认，属于好友

    def as_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "nickname": self.nickname,
            "ip": self.ip,
            "tcp_port": self.tcp_port,
        }


class PeerManager:
    def __init__(self, port=None, nickname="user", discovery_port=DISCOVERY_PORT):
        self.preferred_port = port if port else TCP_PORT
        self.port = None
        self.nickname = nickname
        self._discovery_port = discovery_port

        # 长期身份：每个昵称一份 Ed25519 密钥 + 稳定 node_id；读写失败退化为内存身份
        try:
            identity = identity_mod.load_identity(nickname)
            self.node_id = identity.node_id
            self._identity_priv = identity.private_key
        except Exception:
            self._identity_priv = crypto.generate_identity_private()
            self.node_id = uuid.uuid4().hex
        self._identity_pub_b64 = crypto.identity_public_b64(self._identity_priv)
        self.discovery_enabled = bool(settings.get_discovery_enabled())

        self.event_queue = queue.Queue()
        self._lock = threading.RLock()
        self._peers = {}        # node_id -> PeerRecord（唯一节点表）
        self._sessions = {}     # node_id -> Session（唯一已握手会话）
        self._live = set()      # 所有未关闭的 Session（含握手中、落败的）
        self._connecting = set()    # 正在拨号的 node_id，防双击
        self._pending = set()       # 正在拨号的 (ip, port)，防双击
        self._dial_owners = {}      # (ip, port) -> 拨号发起时已知的 node_id（可能为空）
        self._stop_event = threading.Event()

        self.tcp = None
        self.udp = None

        # 好友表：上次连过的联系人跨重启保留，UDP 关掉也能看到并重连
        with self._lock:
            for node_id, contact in settings.get_contacts().items():
                if node_id == self.node_id:
                    continue
                self._peers[node_id] = PeerRecord(
                    node_id=node_id,
                    nickname=contact["nickname"],
                    ip=contact["ip"],
                    tcp_port=contact["tcp_port"],
                    last_seen=0.0,
                    online=False,
                    trusted=settings.get_trusted_identity(node_id) is not None,
                )

    # ---------- 生命周期 ----------
    def start(self):
        # TCP 先绑端口，UDP 广播才带得出真实端口
        self.tcp = TcpPeer(self.preferred_port, on_accept=self._on_accept)
        self.tcp.start_listen()
        self.port = self.tcp.port

        if self.discovery_enabled:
            self._start_discovery()
        else:
            self._emit({"type": "discovery_disabled"})

        threading.Thread(target=self._housekeeping, daemon=True).start()
        return self.port

    def _start_discovery(self):
        if self.tcp is None or self.udp is not None:
            return
        udp = UdpDiscovery(
            tcp_port=self.port,
            nickname=self.nickname,
            node_id=self.node_id,
            on_peer_seen=self._on_peer_seen,
            discovery_port=self._discovery_port,
            extra_targets=BROADCAST_TARGETS,
            subnet_prefix=BROADCAST_PREFIX,
            port_span=DISCOVERY_PORT_SPAN,
        )
        try:
            udp.start()
        except OSError as exc:
            # 发现端口全被保留/拦截：不崩，退化成手动连接模式
            self.udp = None
            self._emit({"type": "discovery_failed", "error": str(exc)})
            return
        self.udp = udp
        self._emit({"type": "discovery_ready", "port": udp.listen_port})

    def _stop_discovery(self):
        udp, self.udp = self.udp, None
        if udp is not None:
            udp.stop()

    def set_discovery_enabled(self, enabled) -> bool:
        """开关 UDP 自动发现；开关状态写进 settings.json，下次启动沿用。"""
        enabled = bool(enabled)
        settings.set_discovery_enabled(enabled)
        with self._lock:
            self.discovery_enabled = enabled
        if enabled:
            if self.tcp is not None:
                self._start_discovery()
        else:
            self._stop_discovery()
            self._emit({"type": "discovery_disabled"})
        return True

    def stop(self):
        self._stop_event.set()
        if self.udp:
            self.udp.stop()
        with self._lock:
            sessions = list(self._live)
        for session in sessions:
            session.close("shutdown")
        if self.tcp:
            self.tcp.close()

    # ---------- 查询 ----------
    def poll_events(self) -> list:
        events = []
        while True:
            try:
                events.append(self.event_queue.get_nowait())
            except queue.Empty:
                return events

    def peer_list(self) -> list:
        with self._lock:
            ids = set(self._peers) | set(self._sessions)
            result = []
            for node_id in ids:
                rec = self._peers.get(node_id)
                session = self._sessions.get(node_id)
                connected = session is not None and session.ready
                if connected:
                    nickname = session.nickname or node_id[:6]
                    ip = session.addr[0]
                    tcp_port = session.peer_tcp_port
                elif rec is not None:
                    nickname, ip, tcp_port = rec.nickname, rec.ip, rec.tcp_port
                else:
                    continue

                connecting = (node_id in self._connecting or
                              (session is not None and not connected) or
                              (rec is not None and (rec.ip, rec.tcp_port) in self._pending))
                if connected:
                    state = "connected"
                elif connecting:
                    state = "connecting"
                elif rec is not None and rec.online:
                    state = "online"
                else:
                    state = "offline"

                fingerprint = session.fingerprint if connected else ""
                result.append({
                    "node_id": node_id,
                    "nickname": nickname,
                    "ip": ip,
                    "tcp_port": tcp_port,
                    "online": bool((rec is not None and rec.online) or connected),
                    "state": state,
                    "encrypted": bool(fingerprint),
                    "fingerprint": fingerprint or "",
                    "identity_fingerprint": (session.identity_fingerprint
                                             if connected else ""),
                    "trusted": bool(connected or (rec is not None and rec.trusted)),
                })
            return result

    # ---------- 发现 ----------
    def _on_peer_seen(self, node_id, ip, nickname, tcp_port):
        events = []
        with self._lock:
            rec = self._peers.get(node_id)
            if rec is None:
                rec = PeerRecord(node_id=node_id, nickname=nickname, ip=ip,
                                 tcp_port=tcp_port, last_seen=time.time(), online=True)
                self._peers[node_id] = rec
                ev = {"type": "peer_found"}
                ev.update(rec.as_dict())
                events.append(ev)
            else:
                changed = (rec.nickname, rec.ip, rec.tcp_port) != (nickname, ip, tcp_port)
                was_offline = not rec.online
                rec.nickname = nickname
                rec.ip = ip
                rec.tcp_port = tcp_port
                rec.last_seen = time.time()
                if changed or was_offline:
                    rec.online = True
                    ev = {"type": "peer_updated"}
                    ev.update(rec.as_dict())
                    events.append(ev)
        for ev in events:
            self._emit(ev)

    def _housekeeping(self):
        while not self._stop_event.wait(2.0):
            now = time.time()
            lost = []
            with self._lock:
                for node_id, rec in self._peers.items():
                    if not rec.online:
                        continue
                    session = self._sessions.get(node_id)
                    if session is not None and session.ready:
                        continue      # 有活跃会话的节点不判离线
                    if now - rec.last_seen > DISCOVERY_TIMEOUT:
                        rec.online = False
                        lost.append(rec.as_dict())
            for data in lost:
                ev = {"type": "peer_lost"}
                ev.update(data)
                self._emit(ev)

    # ---------- 连接 ----------
    def connect(self, host, port) -> bool:
        """手动连接：在 UI 里填 IP/端口。异步执行，不阻塞 Tk 线程。"""
        host = (host or "").strip()
        try:
            port = int(port)
        except (TypeError, ValueError):
            return False
        if not host or not 0 < port <= 65535:
            return False
        key = (host, port)
        with self._lock:
            if key in self._pending:
                return False
            self._pending.add(key)
        self._emit({"type": "connecting", "node_id": "", "nickname": "",
                    "ip": host, "tcp_port": port})
        threading.Thread(target=self._dial_worker, args=(host, port, None),
                         daemon=True).start()
        return True

    def connect_peer(self, node_id) -> bool:
        with self._lock:
            rec = self._peers.get(node_id)
            if rec is None or node_id in self._connecting:
                return False
            session = self._sessions.get(node_id)
            if session is not None and session.ready:
                return False
            host, port = rec.ip, rec.tcp_port
            if (host, port) in self._pending:
                return False
            self._connecting.add(node_id)
            self._pending.add((host, port))
            self._dial_owners[(host, port)] = node_id
        self._emit({"type": "connecting", "node_id": node_id,
                    "nickname": rec.nickname, "ip": host, "tcp_port": port})
        threading.Thread(target=self._dial_worker, args=(host, port, node_id),
                         daemon=True).start()
        return True

    def disconnect(self, node_id) -> bool:
        with self._lock:
            session = self._sessions.get(node_id)
        if session is None:
            return False
        threading.Thread(target=session.close, args=("user disconnected",),
                         daemon=True).start()
        return True

    def _dial_worker(self, host, port, node_id_hint):
        try:
            conn = self.tcp.connect_to(host, port, timeout=3)
        except OSError as exc:
            with self._lock:
                self._pending.discard((host, port))
                self._dial_owners.pop((host, port), None)
                if node_id_hint:
                    self._connecting.discard(node_id_hint)
            self._emit({"type": "connect_failed", "node_id": node_id_hint or "",
                        "ip": host, "tcp_port": port, "error": str(exc)})
            return

        session = self._new_session(conn, (host, port), is_dialer=True)
        if session is None:
            return
        self._emit({"type": "connecting", "node_id": node_id_hint or "",
                    "nickname": "", "ip": host, "tcp_port": port})
        session.start()

    def _new_session(self, conn, addr, is_dialer) -> Session:
        session = Session(
            conn, addr,
            self_node_id=self.node_id,
            self_nickname=self.nickname,
            self_tcp_port=self.port,
            is_dialer=is_dialer,
            identity_priv=self._identity_priv,
            identity_pub_b64=self._identity_pub_b64,
            on_ready=self._on_session_ready,
            on_chat=self._on_session_chat,
            on_file_begin=self._on_file_begin,
            on_file_progress=self._on_file_progress,
            on_file_complete=self._on_file_complete,
            on_closed=self._on_session_closed,
        )
        with self._lock:
            self._live.add(session)
        return session

    def _on_accept(self, conn, addr):
        self._new_session(conn, addr, is_dialer=False).start()

    # ---------- 会话回调（网络线程，只许塞事件） ----------
    def _on_session_ready(self, session):
        node_id = session.node_id

        # TOFU：对方身份公钥第一次见就记下，之后再变就拒绝并告警
        trusted = settings.get_trusted_identity(node_id)
        if trusted is not None and trusted != session.peer_identity_b64:
            with self._lock:
                rec = self._peers.get(node_id)
                if rec is None:
                    self._peers[node_id] = PeerRecord(
                        node_id=node_id, nickname=session.nickname,
                        ip=session.addr[0], tcp_port=session.peer_tcp_port,
                        last_seen=time.time(), online=True)
                else:
                    rec.nickname = session.nickname
                    rec.ip = session.addr[0]
                    rec.tcp_port = session.peer_tcp_port
                    rec.last_seen = time.time()
                    rec.online = True
            self._emit({
                "type": "fingerprint_changed",
                "node_id": node_id,
                "nickname": session.nickname,
                "ip": session.addr[0],
                "tcp_port": session.peer_tcp_port,
                "previous_identity": trusted,
                "previous_fingerprint": crypto.identity_fingerprint(trusted),
                "current_identity": session.peer_identity_b64,
                "current_fingerprint": session.identity_fingerprint,
            })
            session.close("fingerprint mismatch")
            return

        first_seen = trusted is None
        if first_seen:
            settings.set_trusted_identity(node_id, session.peer_identity_b64)
        # 握手成功的对端进入好友表，下次启动即使 UDP 关着也能看到并重连
        settings.upsert_contact(node_id, session.nickname,
                                session.addr[0], session.peer_tcp_port)

        loser = None
        with self._lock:
            self._connecting.discard(node_id)
            owner = self._dial_owners.pop((session.addr[0], session.addr[1]), None)
            if owner:
                self._connecting.discard(owner)
            self._pending = {p for p in self._pending
                             if not (p[0] == session.addr[0]
                                     and p[1] in (session.addr[1], session.peer_tcp_port))}

            existing = self._sessions.get(node_id)
            if existing is not None and existing is not session:
                # 同一 node_id 出现第二条 ready 会话：保留「node_id 较小一方拨出」的那条
                if self._prefers(session):
                    self._sessions[node_id] = session
                    loser = existing
                else:
                    loser = session
            else:
                self._sessions[node_id] = session

            rec = self._peers.get(node_id)
            if rec is None:
                rec = PeerRecord(node_id=node_id, nickname=session.nickname,
                                 ip=session.addr[0], tcp_port=session.peer_tcp_port,
                                 last_seen=time.time(), online=True, trusted=True)
                self._peers[node_id] = rec
            else:
                rec.nickname = session.nickname
                rec.ip = session.addr[0]
                rec.tcp_port = session.peer_tcp_port
                rec.last_seen = time.time()
                rec.online = True
                rec.trusted = True

        if loser is not None:
            loser.close("duplicate connection")
        if loser is session:
            return      # 自己落败，不报 connected
        self._emit({
            "type": "connected",
            "node_id": node_id,
            "nickname": session.nickname,
            "ip": session.addr[0],
            "tcp_port": session.peer_tcp_port,
            "fingerprint": session.fingerprint,
            "identity_fingerprint": session.identity_fingerprint,
            "first_seen": first_seen,
            "encrypted": True,
        })

    def trust_peer(self, node_id, identity_b64) -> bool:
        """用户确认后，把对方的新身份写进信任表；之后需重新 connect_peer。"""
        ok = settings.set_trusted_identity(node_id, identity_b64)
        if ok:
            with self._lock:
                rec = self._peers.get(node_id)
                if rec is not None:
                    rec.trusted = True
        return ok

    def _prefers(self, session: Session) -> bool:
        """冲突裁决：由 node_id 较小的一方拨出的会话胜出。"""
        return session.is_dialer == (self.node_id < session.node_id)

    def _on_session_chat(self, session, text, ts):
        self._emit({
            "type": "message",
            "direction": "in",
            "node_id": session.node_id,
            "nickname": session.nickname,
            "text": text,
            "ts": ts,
            "broadcast": False,
        })

    def _on_file_begin(self, session, file_id, name, size):
        self._emit({
            "type": "file_begin",
            "direction": "in",
            "node_id": session.node_id,
            "nickname": session.nickname,
            "file_id": file_id,
            "filename": name,
            "size": size,
        })

    def _on_file_progress(self, session, file_id, name, received, size):
        self._emit({
            "type": "file_progress",
            "direction": "in",
            "node_id": session.node_id,
            "file_id": file_id,
            "filename": name,
            "received": received,
            "size": size,
        })

    def _on_file_complete(self, session, file_id, name, path, ok, error):
        self._emit({
            "type": "file_complete",
            "direction": "in",
            "node_id": session.node_id,
            "file_id": file_id,
            "filename": name,
            "path": path,
            "ok": ok,
            "error": error,
        })

    def _on_session_closed(self, session, reason):
        events = []
        with self._lock:
            self._live.discard(session)
            if session.node_id:
                self._connecting.discard(session.node_id)
            owner = self._dial_owners.pop((session.addr[0], session.addr[1]), None)
            if owner:
                self._connecting.discard(owner)
            self._pending.discard((session.addr[0], session.addr[1]))

            node_id = session.node_id
            handshake_done = node_id is not None and session.fingerprint is not None

            if handshake_done and self._sessions.get(node_id) is session:
                del self._sessions[node_id]
                events.append({"type": "disconnected", "node_id": node_id,
                               "nickname": session.nickname, "reason": reason})
            elif not handshake_done:
                events.append({"type": "handshake_failed", "node_id": node_id or "",
                               "nickname": session.nickname or "",
                               "ip": session.addr[0], "tcp_port": session.addr[1],
                               "reason": reason})
            # 握手成功但不是注册会话（冲突落败）→ 安静关闭，不报 disconnected

        for ev in events:
            self._emit(ev)

    # ---------- 发送 ----------
    def send(self, text, node_id=None) -> list:
        text = str(text)
        ts = time.time()
        delivered = []

        if node_id is not None:
            with self._lock:
                session = self._sessions.get(node_id)
            if session is None or not session.ready:
                return []
            if session.send_encrypted(protocol.make_chat(text, ts)):
                delivered.append(node_id)
                self._emit({"type": "message", "direction": "out",
                            "node_id": node_id, "nickname": session.nickname,
                            "text": text, "ts": ts, "broadcast": False})
            return delivered

        with self._lock:
            targets = [(nid, s) for nid, s in self._sessions.items() if s.ready]
        for nid, session in targets:
            if session.send_encrypted(protocol.make_chat(text, ts)):
                delivered.append(nid)
                self._emit({"type": "message", "direction": "out",
                            "node_id": nid, "nickname": session.nickname,
                            "text": text, "ts": ts, "broadcast": True})
        return delivered

    def send_file(self, path, node_id) -> bool:
        path = Path(path)
        try:
            st = path.stat()
        except OSError:
            return False
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_SIZE:
            return False
        with self._lock:
            session = self._sessions.get(node_id)
        if session is None or not session.ready:
            return False
        threading.Thread(target=self._send_file_worker,
                         args=(session, path, node_id), daemon=True).start()
        return True

    def _send_file_worker(self, session: Session, path: Path, node_id):
        name = sanitize_filename(path.name)
        size = path.stat().st_size
        self._emit({"type": "file_begin", "direction": "out", "node_id": node_id,
                    "filename": name, "file_id": "", "size": size})

        def progress(file_id, filename, sent, total):
            self._emit({"type": "file_progress", "direction": "out",
                        "node_id": node_id, "file_id": file_id,
                        "filename": filename, "received": sent, "size": total})

        try:
            file_id, filename, total = session.send_file(path, progress)
        except (SessionClosed, OSError) as exc:
            self._emit({"type": "file_complete", "direction": "out",
                        "node_id": node_id, "file_id": "", "filename": name,
                        "path": str(path), "ok": False, "error": str(exc)})
            return

        self._emit({"type": "file_progress", "direction": "out", "node_id": node_id,
                    "file_id": file_id, "filename": filename,
                    "received": total, "size": total})
        self._emit({"type": "file_complete", "direction": "out", "node_id": node_id,
                    "file_id": file_id, "filename": filename,
                    "path": str(path), "ok": True, "error": ""})

    # ---------- 内部 ----------
    def _emit(self, event: dict):
        self.event_queue.put(event)
