import argparse
import tkinter as tk
from config import NICKNAME
from core.peer_manager import PeerManager
from ui.app import ChatApp
from ui.setup import SetupScreen


def main():
    parser = argparse.ArgumentParser(description="VeChat 局域网聊天")
    parser.add_argument('--port', type=int, default=None,
                        help='可选：固定 TCP 端口；不填就由程序自己找空闲端口')
    parser.add_argument('--nick', default=None,
                        help='可选：昵称界面里的默认值')
    args = parser.parse_args()

    root = tk.Tk()

    setup = SetupScreen(root, args.nick or NICKNAME)
    nick = setup.run()
    if not nick:
        root.destroy()
        return

    root.resizable(True, True)
    root.geometry("780x520")

    manager = PeerManager(args.port, nick)
    try:
        manager.start()
    except OSError as e:
        from tkinter import messagebox
        messagebox.showerror("VeChat 启动失败", f"无法监听端口：{e}")
        root.destroy()
        return

    ChatApp(root, manager)

    def _on_close():
        manager.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    root.mainloop()


if __name__ == '__main__':
    main()
