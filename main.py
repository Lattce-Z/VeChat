"""VeChat 入口：装配 UI 与 PeerManager，不写业务逻辑。"""

import argparse


def main():
    import tkinter as tk
    from tkinter import messagebox

    parser = argparse.ArgumentParser(description="VeChat 局域网加密聊天")
    parser.add_argument('--port', type=int, default=None,
                        help='可选：固定 TCP 端口；不填就由程序自己找空闲端口')
    parser.add_argument('--nick', default=None,
                        help='可选：昵称界面里的默认值（会覆盖 settings.json 里的记录）')
    args = parser.parse_args()

    root = tk.Tk()

    try:
        import cryptography  # noqa: F401  启动即验证加密依赖是否可用
        from config import NICKNAME
        from core.peer_manager import PeerManager
        from core.settings import load_settings, save_settings
        from ui.app import ChatApp
        from ui.setup import SetupScreen
    except ImportError as exc:
        messagebox.showerror(
            "VeChat 启动失败",
            "缺少依赖 cryptography，程序无法启动。\n"
            "请先执行：\n"
            r"venv\Scripts\python.exe -m pip install -r requirements.txt" + f"\n\n{exc}")
        root.destroy()
        return

    saved = load_settings()
    default_nick = args.nick or saved.get("nickname") or NICKNAME

    setup = SetupScreen(root, default_nick)
    nick = setup.run()
    if not nick:
        root.destroy()
        return

    notices = []
    if not save_settings({"nickname": nick}):
        notices.append("配置保存失败：本次昵称只在当前运行期间有效")

    root.resizable(True, True)
    root.geometry("900x560")

    manager = PeerManager(args.port, nick)
    try:
        manager.start()
    except OSError as exc:
        messagebox.showerror("VeChat 启动失败", f"无法监听端口：{exc}")
        root.destroy()
        return

    ChatApp(root, manager, notices=notices)

    def _on_close():
        manager.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    root.mainloop()


if __name__ == '__main__':
    main()
