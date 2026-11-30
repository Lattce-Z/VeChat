TCP_PORT = 5000
DISCOVERY_PORT = 5100
ENCODING = "utf-8"
RECV_BUFFER = 4096
NICKNAME = "user"

# ---- UDP 自动发现 ----
# 默认 5100：避开 5000-5010 这类常被其他软件占用的端口，
# 也避开 Windows 动态端口段（49152 起，Hyper-V / WSL 会在里面预留）。
# 如果本机 netsh int ipv4 show excludedportrange protocol=udp 命中这一段，改成保留段之外的端口。
# 除 255.255.255.255、127.0.0.1 和各网卡的定向广播之外，
# 还想往哪些地址发广播就填在这里，例如 ["192.168.1.255"]
BROADCAST_TARGETS = []

# 网卡定向广播用的掩码前缀：家用 /24 填 24，大网段（/16）改 16
BROADCAST_PREFIX = 24

# 发现端口被占用/被安全软件拦截（WinError 10013）时，往后顺延试几个端口。
# 所有候选端口都会同时广播，所以两端即使落在不同端口也能互相找到。
DISCOVERY_PORT_SPAN = 3
