import tkinter as tk
from tkinter import scrolledtext, ttk


class ChatApp:
    def __init__(self, root, manager):
        self.root = root
        self.manager = manager
        self._peer_rows = []        # 与 Listbox 行一一对应：[{node_id, nickname, ip, tcp_port}]
        self._peer_snapshot = None
        self._build()
        self._poll()

    def _build(self):
        port = getattr(self.manager, "port", None)
        self.root.title(f"VeChat - {self.manager.nickname}" + (f" (端口 {port})" if port else ""))

        # 顶部：手动连接栏
        top = tk.Frame(self.root)
        top.pack(fill=tk.X)
        self.ip_entry = tk.Entry(top)
        self.ip_entry.insert(0, "127.0.0.1")
        self.ip_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.port_entry = tk.Entry(top, width=8)
        self.port_entry.insert(0, "5000")
        self.port_entry.pack(side=tk.LEFT)
        tk.Button(top, text="Connect", command=self._on_connect).pack(side=tk.LEFT)

        # 中部：左边聊天框，右边在线用户列表
        middle = tk.Frame(self.root)
        middle.pack(fill=tk.BOTH, expand=True)

        self.chat_box = scrolledtext.ScrolledText(middle, state=tk.DISABLED)
        self.chat_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        side = tk.Frame(middle, width=170)
        side.pack(side=tk.RIGHT, fill=tk.Y)
        tk.Label(side, text="在线用户").pack(anchor=tk.W)
        self.peer_list = tk.Listbox(side, width=22, exportselection=False)
        self.peer_list.pack(fill=tk.BOTH, expand=True)

        # 底部：输入框 + 发送 + 单发/群发
        bottom = tk.Frame(self.root)
        bottom.pack(fill=tk.X)
        self.input_entry = tk.Entry(bottom)
        self.input_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.input_entry.bind("<Return>", lambda e: self._on_send())

        tk.Button(bottom, text="Send", command=self._on_send).pack(side=tk.LEFT)

        self.mode_var = tk.StringVar(value="群发")
        self.mode_box = ttk.Combobox(bottom, textvariable=self.mode_var,
                                     values=("群发", "单发"), state="readonly", width=5)
        self.mode_box.pack(side=tk.LEFT, padx=(4, 0))
        self.mode_box.bind("<<ComboboxSelected>>", lambda e: self._on_mode_change())

    def _on_mode_change(self):
        if self.mode_var.get() == "单发":
            self._append("已切换为单发：请在右侧“在线用户”里选中一个联系人")
        else:
            self._append("已切换为群发：发送给所有已连接用户")

    def _on_connect(self):
        host = self.ip_entry.get().strip()
        try:
            port = int(self.port_entry.get().strip())
        except ValueError:
            self._append("端口必须是数字")
            return
        try:
            self.manager.connect(host, port)
            self._append(f"已连接 {host}:{port}")
        except OSError as e:
            self._append(f"连接失败: {e}")

    def _selected_peer(self):
        sel = self.peer_list.curselection()
        if not sel:
            return None
        idx = sel[0]
        if idx >= len(self._peer_rows):
            return None
        return self._peer_rows[idx]

    def _on_send(self):
        text = self.input_entry.get().strip()
        if not text:
            return

        if self.mode_var.get() == "单发":
            peer = self._selected_peer()
            if peer is None:
                self._append("单发失败：请先在右侧“在线用户”里选中一个联系人")
                return
            if self.manager.send(text, peer["node_id"]):
                self._append(f"我 → {peer['nickname']}: {text}")
                self.input_entry.delete(0, "end")
            else:
                self._append(f"单发失败：与 {peer['nickname']} 的连接已断开")
            return

        sent = self.manager.send(text)
        self._append(f"我: {text}" if sent else f"我: {text}（当前没有已连接的节点）")
        self.input_entry.delete(0, "end")

    def _append(self, line):
        self.chat_box.configure(state="normal")
        self.chat_box.insert("end", line + "\n")
        self.chat_box.see("end")
        self.chat_box.configure(state="disabled")

    def _refresh_peers(self):
        peers = self.manager.peer_list()
        peers.sort(key=lambda p: (p["nickname"], p["ip"]))
        snapshot = [(p["node_id"], p["nickname"], p["ip"], p["tcp_port"]) for p in peers]
        if snapshot == self._peer_snapshot:
            return

        keep = self._selected_peer()
        keep_id = keep["node_id"] if keep else None

        self._peer_snapshot = snapshot
        self._peer_rows = [{"node_id": nid, "nickname": nick, "ip": ip, "tcp_port": port}
                           for nid, nick, ip, port in snapshot]
        self.peer_list.delete(0, "end")
        for i, row in enumerate(self._peer_rows):
            self.peer_list.insert("end", f"{row['nickname']}  {row['ip']}:{row['tcp_port']}")
            if row["node_id"] == keep_id:
                self.peer_list.selection_set(i)

    def _poll(self):
        for msg in self.manager.poll():
            self._append(msg)

        for ev in self.manager.poll_events():
            if ev[0] == "peer_found":
                self._append(f"发现新用户: {ev[2]} @ {ev[1]}:{ev[3]}")
            elif ev[0] == "peer_lost":
                self._append(f"用户 {ev[2]} @ {ev[1]} 离线")
            elif ev[0] == "connected":
                self._append(f"已自动连接 {ev[1]}:{ev[2]}")
            elif ev[0] == "connect_failed":
                self._append(f"自动连接 {ev[1]}:{ev[2]} 失败: {ev[3]}")
            elif ev[0] == "discovery_ready":
                self._append(f"自动发现已启动（UDP {ev[1]}）")
            elif ev[0] == "discovery_failed":
                self._append(f"自动发现不可用: {ev[1]}")
                self._append("可手动填对方 IP:端口 点 Connect 聊天；也可放行安全软件或改 config.DISCOVERY_PORT")

        self._refresh_peers()
        self.root.after(100, self._poll)
