"""主界面：联系人列表 + 每联系人独立会话 + 手动连接 + 文件发送。

线程纪律：本文件只在 Tk 主线程执行；网络事件由 `root.after(100, ...)` 轮询
`manager.poll_events()` 拿到，任何网络/文件线程都不直接碰控件。
"""

import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

STATE_TEXT = {
    "connected": "已连接",
    "connecting": "连接中",
    "online": "在线",
    "offline": "离线",
}


class ChatApp:
    def __init__(self, root, manager, notices=None):
        self.root = root
        self.manager = manager

        self._rows = []                 # Listbox 行 -> node_id
        self._by_id = {}                # node_id -> 最新快照
        self._selected_node_id = None
        self._conversations = {}        # node_id -> [entry]
        self._unread = {}               # node_id -> 未读数
        self._fingerprint_win = None

        self._build()
        for text in (notices or []):
            self._set_status(text)
        self._poll()

    # ---------- 构建界面 ----------
    def _build(self):
        port = getattr(self.manager, "port", None)
        title = f"VeChat - {self.manager.nickname}"
        if port:
            title += f"（端口 {port}）"
        self.root.title(title)

        # 底部：输入 / 发送 / 群发
        bottom = tk.Frame(self.root)
        bottom.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 4))
        self.input_entry = tk.Entry(bottom)
        self.input_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.input_entry.bind("<Return>", lambda e: self._on_send())
        ttk.Button(bottom, text="发送", command=self._on_send).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(bottom, text="发送文件", command=self._on_send_file).pack(side=tk.LEFT, padx=(6, 0))
        self.broadcast_var = tk.BooleanVar(master=self.root, value=False)
        ttk.Checkbutton(bottom, text="群发", variable=self.broadcast_var).pack(side=tk.LEFT, padx=(8, 0))

        # 状态栏 + 进度条
        status_bar = tk.Frame(self.root)
        status_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=8)
        self.status_label = tk.Label(status_bar, text="就绪", anchor=tk.W)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.progress = ttk.Progressbar(self.root, mode="determinate", maximum=100)
        self.progress.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 4))

        # 主体：左联系人 / 右会话
        outer = tk.Frame(self.root)
        outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 4))

        left = tk.Frame(outer, width=235)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 6))
        left.pack_propagate(False)
        tk.Label(left, text="好友 / 信任联系人", anchor=tk.W).pack(fill=tk.X)
        self.discovery_var = tk.BooleanVar(
            master=self.root,
            value=bool(getattr(self.manager, "discovery_enabled", False)))
        ttk.Checkbutton(left, text="UDP 自动发现", variable=self.discovery_var,
                        command=self._on_toggle_discovery).pack(fill=tk.X, pady=(2, 2))
        self.peer_list = tk.Listbox(left, exportselection=False, activestyle="dotbox")
        self.peer_list.pack(fill=tk.BOTH, expand=True, pady=4)
        self.peer_list.bind("<<ListboxSelect>>", self._on_select)

        buttons = tk.Frame(left)
        buttons.pack(fill=tk.X)
        ttk.Button(buttons, text="连接", command=self._on_connect_selected).pack(
            side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(buttons, text="断开", command=self._on_disconnect).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        manual = tk.LabelFrame(left, text="手动连接")
        manual.pack(fill=tk.X, pady=(8, 0))
        tk.Label(manual, text="IP").grid(row=0, column=0, sticky=tk.W, padx=(4, 2), pady=(4, 2))
        self.ip_entry = tk.Entry(manual, width=14)
        self.ip_entry.insert(0, "127.0.0.1")
        self.ip_entry.grid(row=0, column=1, sticky=tk.EW, pady=(4, 2))
        tk.Label(manual, text="端口").grid(row=1, column=0, sticky=tk.W, padx=(4, 2), pady=(0, 4))
        self.port_entry = tk.Entry(manual, width=14)
        self.port_entry.insert(0, "5000")
        self.port_entry.grid(row=1, column=1, sticky=tk.EW, pady=(0, 4))
        ttk.Button(manual, text="手动连接", command=self._on_manual_connect).grid(
            row=2, column=0, columnspan=2, sticky=tk.EW, padx=4, pady=(0, 4))
        manual.columnconfigure(1, weight=1)
        self.ip_entry.bind("<Return>", lambda e: self._on_manual_connect())
        self.port_entry.bind("<Return>", lambda e: self._on_manual_connect())

        right = tk.Frame(outer)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        header = tk.Frame(right)
        header.pack(fill=tk.X)
        self.info_label = tk.Label(header, text="未选择联系人", anchor=tk.W)
        self.info_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.fingerprint_btn = ttk.Button(header, text="核对指纹",
                                          command=self._show_fingerprint_dialog,
                                          state=tk.DISABLED)
        self.fingerprint_btn.pack(side=tk.RIGHT)
        self.chat_box = scrolledtext.ScrolledText(right, state=tk.DISABLED, wrap=tk.WORD)
        self.chat_box.pack(fill=tk.BOTH, expand=True, pady=(4, 0))

    # ---------- 联系人列表（增量刷新） ----------
    def _row_label(self, peer: dict) -> str:
        state = STATE_TEXT.get(peer.get("state"), peer.get("state", ""))
        mark = "✓ " if peer.get("trusted") else ""
        text = f"{mark}{peer['nickname']} [{state}] {peer['ip']}:{peer['tcp_port']}"
        unread = self._unread.get(peer["node_id"], 0)
        if unread:
            text += f" ({unread})"
        return text

    def _refresh_peers(self):
        peers = self.manager.peer_list()
        order = {"connected": 0, "connecting": 1, "online": 2, "offline": 3}
        peers.sort(key=lambda p: (order.get(p.get("state"), 4),
                                  not p.get("trusted"),
                                  (p.get("nickname") or "").lower(),
                                  p.get("ip", ""),
                                  p.get("tcp_port", 0)))
        desired = [p["node_id"] for p in peers]

        # 1) 删掉已不在列表里的行（倒序删除，索引才不飘）
        for i in range(len(self._rows) - 1, -1, -1):
            if self._rows[i] not in desired:
                del self._rows[i]
                self.peer_list.delete(i)

        # 2) 按目标顺序补齐 / 挪位
        for i, nid in enumerate(desired):
            if i < len(self._rows) and self._rows[i] == nid:
                continue
            if nid in self._rows:
                old = self._rows.index(nid)
                self.peer_list.delete(old)
                del self._rows[old]
            self.peer_list.insert(i, "")
            self._rows.insert(i, nid)

        # 3) 原地更新每行文字（不重建整个 Listbox）
        self._by_id = {p["node_id"]: p for p in peers}
        for i, peer in enumerate(peers):
            text = self._row_label(peer)
            try:
                current = self.peer_list.get(i)
            except tk.TclError:
                continue
            if current != text:
                self.peer_list.delete(i)
                self.peer_list.insert(i, text)

        # 4) 恢复选中（delete/insert 会打乱选中状态）
        self.peer_list.selection_clear(0, "end")
        if self._selected_node_id in self._by_id:
            idx = self._rows.index(self._selected_node_id)
            self.peer_list.selection_set(idx)
            self.peer_list.activate(idx)
            self.peer_list.see(idx)
        elif self._selected_node_id is not None:
            self._selected_node_id = None
        self._update_header()

    def _update_header(self):
        peer = self._by_id.get(self._selected_node_id)
        if peer is None:
            self.info_label.configure(text="未选择联系人：在左侧列表里选一个")
            self.fingerprint_btn.configure(state=tk.DISABLED)
            return
        state = STATE_TEXT.get(peer.get("state"), peer.get("state", ""))
        parts = [peer["nickname"], state, f"{peer['ip']}:{peer['tcp_port']}"]
        if peer.get("trusted"):
            parts.append("已信任")
        if peer.get("encrypted"):
            parts.append(f"已加密 会话指纹 {peer.get('fingerprint', '')}")
            self.fingerprint_btn.configure(state=tk.NORMAL)
        else:
            parts.append("未加密")
            self.fingerprint_btn.configure(state=tk.DISABLED)
        self.info_label.configure(text="  ·  ".join(parts))

    # ---------- 指纹核对 ----------
    def _show_fingerprint_dialog(self):
        peer = self._selected_peer()
        if peer is None or not peer.get("encrypted"):
            self._set_status("当前没有已加密的会话")
            return
        if self._fingerprint_win is not None and self._fingerprint_win.winfo_exists():
            self._fingerprint_win.lift()
            self._fingerprint_win.focus_set()
            return

        fingerprint = peer.get("fingerprint", "")
        identity_fp = peer.get("identity_fingerprint", "")
        grouped = " ".join(fingerprint[i:i + 4] for i in range(0, len(fingerprint), 4))

        win = tk.Toplevel(self.root)
        self._fingerprint_win = win
        win.title(f"指纹核对 - {peer['nickname']}")
        win.transient(self.root)
        win.resizable(False, False)

        frame = tk.Frame(win, padx=16, pady=12)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(frame, text="会话指纹（双方应完全一致）", anchor=tk.W).pack(anchor=tk.W)
        entry = tk.Entry(frame, width=26, justify=tk.CENTER, relief=tk.SUNKEN,
                         state="readonly", readonlybackground="white",
                         font=("Consolas", 14))
        entry.pack(fill=tk.X, pady=(4, 6))
        entry.configure(state=tk.NORMAL)
        entry.delete(0, "end")
        entry.insert(0, grouped or "—")
        entry.configure(state="readonly")
        ttk.Button(frame, text="复制会话指纹",
                   command=lambda: self._copy_fingerprint(grouped)).pack(anchor=tk.W)

        tk.Label(frame, text=f"对方身份指纹：{identity_fp or '—'}", anchor=tk.W).pack(
            anchor=tk.W, pady=(10, 0))
        ttk.Button(frame, text="复制身份指纹",
                   command=lambda: self._copy_fingerprint(identity_fp)).pack(
            anchor=tk.W, pady=(4, 0))

        tk.Label(frame, fg="#555", justify=tk.LEFT,
                 text=("请通过当面、电话等可信渠道与对方核对同一串字符。\n"
                       "首次连接会自动记录对方身份指纹，之后发生变化会告警并拒绝连接。")).pack(
            anchor=tk.W, pady=(10, 0))
        ttk.Button(frame, text="关闭", command=win.destroy).pack(anchor=tk.E, pady=(10, 0))

        win.update_idletasks()
        x = self.root.winfo_rootx() + max((self.root.winfo_width() - win.winfo_width()) // 2, 0)
        y = self.root.winfo_rooty() + max((self.root.winfo_height() - win.winfo_height()) // 3, 0)
        win.geometry(f"+{x}+{y}")

    def _copy_fingerprint(self, value):
        if not value:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self._set_status("指纹已复制到剪贴板")

    def _on_fingerprint_changed(self, event):
        node_id = event.get("node_id")
        old_fp = event.get("previous_fingerprint", "")
        new_fp = event.get("current_fingerprint", "")
        text = (f"安全警告：{event.get('nickname', '')} 的身份指纹变化 "
                f"（{old_fp} → {new_fp}），已拒绝连接")
        self._sys_message(node_id, text)
        self._set_status(text)
        answer = messagebox.askyesno(
            "VeChat 安全警告",
            f"与 {event.get('nickname', '')}（{event.get('ip')}:{event.get('tcp_port')}）"
            f"握手时发现身份指纹与上次记录不一致：\n\n"
            f"上次：{old_fp}\n本次：{new_fp}\n\n"
            "对方可能重装程序换了身份，也可能是中间人攻击。\n"
            "只有确认对方身份后才应信任新指纹。\n\n是否信任新指纹并重新连接？",
            icon="warning", parent=self.root)
        if answer:
            identity = event.get("current_identity", "")
            if (self.manager.trust_peer(node_id, identity)
                    and self.manager.connect_peer(node_id)):
                self._set_status("已信任新指纹，正在重新连接…")
            else:
                self._set_status("已信任新指纹，但暂时无法连接对方")
        else:
            self._set_status("已拒绝连接：身份指纹不一致")

    def _on_select(self, _event=None):
        sel = self.peer_list.curselection()
        if not sel:
            return
        idx = sel[0]
        if idx >= len(self._rows):
            return
        node_id = self._rows[idx]
        if node_id == self._selected_node_id:
            return
        self._selected_node_id = node_id
        self._unread.pop(node_id, None)
        self._render_conversation(node_id)
        self._update_header()

    def _selected_peer(self):
        return self._by_id.get(self._selected_node_id)

    # ---------- 会话渲染 ----------
    def _conversation(self, node_id):
        return self._conversations.setdefault(node_id, [])

    @staticmethod
    def _entry_line(entry: dict) -> str:
        ts = time.strftime("%H:%M:%S", time.localtime(entry.get("ts") or time.time()))
        kind = entry.get("kind")
        if kind == "me":
            who = "我（群发）" if entry.get("broadcast") else "我"
            return f"[{ts}] {who}: {entry['text']}"
        if kind == "peer":
            return f"[{ts}] {entry.get('nickname') or '对方'}: {entry['text']}"
        return f"[{ts}] · {entry['text']}"

    def _add_entry(self, node_id, kind, text, ts=None, nickname="", broadcast=False):
        entry = {"kind": kind, "text": text, "ts": ts or time.time(),
                 "nickname": nickname, "broadcast": broadcast}
        self._conversation(node_id).append(entry)
        if node_id == self._selected_node_id:
            self._append_line(self._entry_line(entry))
        elif kind != "me":
            self._unread[node_id] = self._unread.get(node_id, 0) + 1

    def _append_line(self, line: str):
        self.chat_box.configure(state=tk.NORMAL)
        self.chat_box.insert("end", line + "\n")
        self.chat_box.see("end")
        self.chat_box.configure(state=tk.DISABLED)

    def _render_conversation(self, node_id):
        self.chat_box.configure(state=tk.NORMAL)
        self.chat_box.delete("1.0", "end")
        for entry in self._conversations.get(node_id, []):
            self.chat_box.insert("end", self._entry_line(entry) + "\n")
        self.chat_box.see("end")
        self.chat_box.configure(state=tk.DISABLED)

    def _sys_message(self, node_id, text):
        if node_id:
            self._add_entry(node_id, "system", text)
        elif self._selected_node_id:
            self._add_entry(self._selected_node_id, "system", text)
        else:
            self._set_status(text)

    # ---------- 操作 ----------
    def _on_toggle_discovery(self):
        enabled = bool(self.discovery_var.get())
        self.manager.set_discovery_enabled(enabled)
        if enabled:
            self._set_status("自动发现已开启：UDP 广播已发出")
        else:
            self._set_status("自动发现已关闭：只显示已保存的好友")

    def _on_connect_selected(self):
        peer = self._selected_peer()
        if peer is None:
            self._set_status("请先在左侧选择联系人")
            return
        if peer["state"] == "connected":
            self._set_status(f"与 {peer['nickname']} 已经连接")
            return
        if self.manager.connect_peer(peer["node_id"]):
            self._set_status(f"正在连接 {peer['nickname']}…")
        else:
            self._set_status("无法连接：该联系人已在连接过程中")

    def _on_disconnect(self):
        peer = self._selected_peer()
        if peer is None:
            self._set_status("请先在左侧选择联系人")
            return
        if self.manager.disconnect(peer["node_id"]):
            self._set_status(f"正在断开 {peer['nickname']}…")
        else:
            self._set_status("该联系人当前没有会话")

    def _on_manual_connect(self):
        host = self.ip_entry.get().strip() or "127.0.0.1"
        try:
            port = int(self.port_entry.get().strip())
        except ValueError:
            self._set_status("端口必须是数字")
            return
        if not 0 < port <= 65535:
            self._set_status("端口范围应为 1-65535")
            return
        if self.manager.connect(host, port):
            self._set_status(f"正在连接 {host}:{port}…")
        else:
            self._set_status("连接请求已在处理中")

    def _on_send(self):
        text = self.input_entry.get().strip()
        if not text:
            return
        if self.broadcast_var.get():
            sent = self.manager.send(text, None)
            if sent:
                self._set_status(f"已群发给 {len(sent)} 个联系人")
                self.input_entry.delete(0, "end")
            else:
                self._set_status("群发失败：当前没有已连接的会话")
            return

        peer = self._selected_peer()
        if peer is None:
            self._set_status("请先在左侧选择联系人")
            return
        if peer["state"] != "connected":
            self._set_status("发送失败：该联系人尚未连接")
            return
        if self.manager.send(text, peer["node_id"]):
            self.input_entry.delete(0, "end")
        else:
            self._set_status("发送失败：连接已断开")

    def _on_send_file(self):
        peer = self._selected_peer()
        if peer is None:
            self._set_status("请先在左侧选择联系人")
            return
        if peer["state"] != "connected":
            self._set_status("发送文件失败：该联系人尚未连接")
            return
        path = filedialog.askopenfilename(title="选择要发送的文件")
        if not path:
            return
        if self.manager.send_file(path, peer["node_id"]):
            self._set_status(f"开始发送：{path}")
            self.progress["value"] = 0
        else:
            self._set_status("发送失败：文件不存在、超过 2 GiB 或会话已断开")

    # ---------- 事件 ----------
    def _poll(self):
        try:
            for event in self.manager.poll_events():
                self._on_event(event)
            self._refresh_peers()
        finally:
            if self.root.winfo_exists():
                self.root.after(100, self._poll)

    def _on_event(self, event: dict):
        kind = event.get("type")
        node_id = event.get("node_id")

        if kind == "discovery_ready":
            self.discovery_var.set(True)
            self._set_status(f"自动发现已启动（UDP {event.get('port')}）")
        elif kind == "discovery_disabled":
            self.discovery_var.set(False)
            self._set_status("自动发现已关闭：只显示已保存的好友")
        elif kind == "discovery_failed":
            self._set_status("自动发现不可用，可用左侧「手动连接」填对方 IP:端口")
            self._sys_message(None, f"自动发现不可用：{event.get('error')}")
        elif kind == "peer_found":
            self._sys_message(node_id, f"发现联系人 {event['nickname']} @ "
                                       f"{event['ip']}:{event['tcp_port']}")
        elif kind == "peer_updated":
            self._sys_message(node_id, f"联系人已更新：{event['nickname']} @ "
                                       f"{event['ip']}:{event['tcp_port']}")
        elif kind == "peer_lost":
            self._sys_message(node_id, f"{event['nickname']} 已离线（仍保留在列表）")
        elif kind == "connecting":
            text = f"正在连接 {event['ip']}:{event['tcp_port']}…"
            if node_id:
                self._sys_message(node_id, text)
            self._set_status(text)
        elif kind == "connected":
            note = "，首次记录对方身份指纹" if event.get("first_seen") else ""
            self._sys_message(node_id, f"已与 {event['nickname']} 建立加密会话，"
                                       f"会话指纹 {event.get('fingerprint', '')}{note}")
            self._set_status(f"已连接 {event['nickname']}")
        elif kind == "fingerprint_changed":
            self._on_fingerprint_changed(event)
        elif kind == "connect_failed":
            text = f"连接 {event['ip']}:{event['tcp_port']} 失败：{event['error']}"
            if node_id:
                self._sys_message(node_id, text)
            self._set_status(text)
        elif kind == "handshake_failed":
            text = f"握手失败（{event['ip']}）：{event['reason']}"
            if node_id:
                self._sys_message(node_id, text)
            self._set_status(text)
        elif kind == "disconnected":
            self._sys_message(node_id, f"会话已断开：{event.get('reason', '')}")
            self._set_status("会话已断开")
        elif kind == "message":
            self._on_message_event(event)
        elif kind == "file_begin":
            verb = "接收" if event.get("direction") == "in" else "发送"
            self._sys_message(node_id, f"{verb}文件 {event['filename']}"
                                       f"（{self._fmt_size(event.get('size', 0))}）…")
            self._set_status(f"{verb} {event['filename']} 0%")
            self.progress["value"] = 0
        elif kind == "file_progress":
            total = event.get("size") or 0
            pct = int(event.get("received", 0) * 100 / total) if total else 100
            verb = "接收" if event.get("direction") == "in" else "发送"
            self.progress["value"] = pct
            self._set_status(f"{verb} {event['filename']} {pct}%")
        elif kind == "file_complete":
            if event.get("ok"):
                if event.get("direction") == "in":
                    text = f"文件已保存：{event.get('path', '')}"
                else:
                    text = f"文件已发送：{event['filename']}"
                self.progress["value"] = 100
            else:
                text = f"文件传输失败（{event['filename']}）：{event.get('error', '')}"
                self.progress["value"] = 0
            self._sys_message(node_id, text)
            self._set_status(text)

    def _on_message_event(self, event):
        node_id = event.get("node_id")
        if not node_id:
            return
        if event.get("direction") == "out":
            self._add_entry(node_id, "me", event.get("text", ""),
                            ts=event.get("ts"), broadcast=event.get("broadcast", False))
        else:
            self._add_entry(node_id, "peer", event.get("text", ""),
                            ts=event.get("ts"), nickname=event.get("nickname", ""))

    # ---------- 杂项 ----------
    def _set_status(self, text: str):
        self.status_label.configure(text=text)

    @staticmethod
    def _fmt_size(size: int) -> str:
        value = float(size or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
            value /= 1024
        return f"{value:.1f} GB"
