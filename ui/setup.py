import tkinter as tk
from tkinter import ttk


class SetupScreen:
    """
    启动前的昵称界面。
    直接铺在 root 上而不是弹 Toplevel —— Toplevel+transient 的父窗口一旦
    withdraw，子窗口在 Windows 上会跟着不显示，再配 grab_set 就是"无窗口且卡死"。
    """

    MAX_LEN = 16

    def __init__(self, root, default_nick="user"):
        self.root = root
        self.result = None
        self._done = tk.StringVar(master=root, value="")

        root.title("VeChat - 启动")
        root.resizable(False, False)

        self.frame = tk.Frame(root, padx=18, pady=14)
        self.frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(self.frame, text="输入你的昵称").pack(anchor=tk.W)

        self.entry = tk.Entry(self.frame, width=26)
        self.entry.insert(0, default_nick)
        self.entry.pack(fill=tk.X, pady=(6, 2))
        self.entry.select_range(0, "end")
        self.entry.icursor("end")
        self.entry.bind("<Return>", lambda e: self._on_ok())

        tk.Label(self.frame, text="端口无需填写，程序会自己选一个空闲端口",
                 fg="gray").pack(anchor=tk.W)

        self.hint = tk.Label(self.frame, text="", fg="#c0392b")
        self.hint.pack(anchor=tk.W, pady=(4, 0))

        btns = tk.Frame(self.frame)
        btns.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(btns, text="开始聊天", command=self._on_ok).pack(side=tk.RIGHT)
        ttk.Button(btns, text="退出", command=self._on_cancel).pack(side=tk.RIGHT, padx=(0, 6))

        self.root.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.root.bind("<Escape>", lambda e: self._on_cancel())
        self._center()

    def _center(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"+{max((sw - w) // 2, 0)}+{max((sh - h) // 3, 0)}")

    def _on_ok(self):
        nick = self.entry.get().strip()
        if not nick:
            self.hint.configure(text="昵称不能为空")
            return
        if len(nick) > self.MAX_LEN:
            self.hint.configure(text=f"昵称最多 {self.MAX_LEN} 个字符")
            return
        self.result = nick
        self._done.set("ok")

    def _on_cancel(self):
        self.result = None
        self._done.set("cancel")

    def run(self):
        """显示界面并等用户操作；返回昵称，取消返回 None。"""
        self.entry.focus_set()
        if not self.root.winfo_viewable():
            self.root.deiconify()
        self.root.wait_variable(self._done)
        self.root.unbind("<Escape>")
        self.frame.destroy()
        return self.result
