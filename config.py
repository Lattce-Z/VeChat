"""全局常量配置。

所有模块只从这里取常量，避免魔法数字散落在代码里。
"""

import sys
from pathlib import Path

# ---------- 网络 ----------
TCP_PORT = 5000
ENCODING = "utf-8"
NICKNAME = "user"

# 协议版本号：hello 里携带，双方必须一致，否则握手失败（v2 = 身份密钥 + 签名）
PROTOCOL_VERSION = 2
# 握手超时：建链后这么久还没完成公钥交换就放弃这条连接
HELLO_TIMEOUT = 5.0

# ---------- UDP 自动发现 ----------
# 默认 5100：避开 5000-5010 这类常被其他软件占用的端口，
# 也避开 Windows 动态端口段（49152 起，Hyper-V / WSL 会在里面预留）。
# 如果本机 netsh int ipv4 show excludedportrange protocol=udp 命中这一段，改成保留段之外的端口。
# 除 255.255.255.255、127.0.0.1 和各网卡的定向广播之外，
# 还想往哪些地址发广播就填在这里，例如 ["192.168.1.255"]
DISCOVERY_PORT = 5100
BROADCAST_TARGETS = []

# 网卡定向广播用的掩码前缀：家用 /24 填 24，大网段（/16）改 16
BROADCAST_PREFIX = 24

# 发现端口被占用/被安全软件拦截（WinError 10013）时，往后顺延试几个端口。
# 所有候选端口都会同时广播，所以两端即使落在不同端口也能互相找到。
DISCOVERY_PORT_SPAN = 3

# 超过这么久没收到该节点的广播就判定离线（有活跃会话的节点除外）
DISCOVERY_TIMEOUT = 10.0

# 自动发现默认关闭：只显示已保存的好友，避免一启动就被同网段陌生设备刷屏
DISCOVERY_ENABLED_DEFAULT = False

# ---------- 文件传输 ----------
FILE_CHUNK_SIZE = 64 * 1024          # 每个 file_chunk 的原始字节数
FILE_RECV_DIR = "received_files"     # 接收目录（位于应用目录下）
MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024   # 单个文件上限 2 GiB
MAX_FILENAME_LEN = 128               # 净化后的文件名最大长度（含扩展名）
MAX_ACTIVE_INCOMING = 4              # 同一条会话上同时进行的接收任务上限
FILE_PROGRESS_INTERVAL = 0.1         # 进度事件最小间隔（秒）

# ---------- 本地配置 ----------
SETTINGS_FILE = "settings.json"
IDENTITY_FILE = "identity.json"      # 长期身份密钥（Ed25519），不要外传


def app_dir() -> Path:
    """应用所在目录。

    打包后（PyInstaller）是 exe 所在目录，源码运行时是项目根目录。
    接收文件目录和 settings.json 都放在这里，保证"数据跟着程序走"。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent
