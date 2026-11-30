# **README**

下面给你一套**作业规模刚好、又能体现分层设计**的文件架构。原则是：核心逻辑和界面分离，协议单独抽出来，后续加 UDP 发现或加密时不用改主流程。

## 一、推荐目录结构

```
p2p_chat/
├── main.py                  # 程序入口：解析参数、启动 GUI
├── config.py                # 常量配置：端口、编码、缓冲区大小
├── core/
│   ├── __init__.py
│   ├── protocol.py          # 消息编解码（换行符 / 长度前缀）
│   ├── tcp_peer.py          # TCP 监听 + 连接 + 收发线程
│   ├── udp_discovery.py     # UDP 广播发现（可选加分）
│   └── peer_manager.py      # 管理所有对等节点、消息队列
├── ui/
│   ├── __init__.py
│   ├── setup.py             # 启动前的昵称小窗口
│   └── app.py               # tkinter 界面，轮询 queue 更新
└── README.md                # 运行说明、演示步骤
```

如果老师要求“结构清晰”，这套已经够了；如果只想快速交作业，可以退化成 `main.py + chat.py + ui.py` 三个文件，职责划分不变。

## 二、每个文件的职责

### `config.py`
集中放常量，避免到处写魔法数字。

```python
TCP_PORT = 5000
DISCOVERY_PORT = 5100
ENCODING = "utf-8"
RECV_BUFFER = 4096
NICKNAME = "user"

BROADCAST_TARGETS = []      # 额外广播地址，例如 ["192.168.1.255"]
BROADCAST_PREFIX = 24       # 网卡定向广播的掩码前缀，/16 网段改成 16
```

### `core/protocol.py`
只负责“消息 ↔ 字节”的转换，不碰 socket。这是最容易被老师问“为什么单独抽出来”的地方，答：**协议和传输解耦，换 TCP/UDP 不影响编解码**。

```python
# 方案 1：换行符分隔（作业推荐，简单）
def encode(msg: str) -> bytes:
    return (msg + "\n").encode("utf-8")

def decode_line(line: str) -> str:
    return line.rstrip("\n")
```

如果用长度前缀 JSON，就在这里放 `send_msg` / `recv_msg` / `recv_exact`，`tcp_peer.py` 只调用不关心细节。

### `core/tcp_peer.py`
封装一个 TCP 节点，核心是“监听线程 + 每个连接的接收线程”。

```python
class TcpPeer:
    def __init__(self, port, on_message, on_peer_change):
        ...
    def start_listen(self):        # 启动 accept 线程
    def connect_to(self, host, port):  # 主动连接，返回 conn
    def send_to(self, conn, msg):  # 调 protocol.encode + sendall
    def _recv_loop(self, conn):    # 每个连接一个线程，收到消息调 on_message
    def close_all(self):
```

关键设计：**不直接操作 GUI**，收到消息只回调 `on_message(addr, text)`，由上层塞进队列。

### `core/udp_discovery.py`（可选）
只做局域网发现，不传聊天消息。

```python
class UdpDiscovery:
    def __init__(self, tcp_port, nickname, on_peer_found):
        ...
    def start(self):       # 绑定 UDP 端口 + 启动接收线程
    def broadcast(self):   # 往 255.255.255.255 发自己的昵称和 TCP 端口
    def stop(self):
```

发现到的节点通过 `on_peer_found(ip, nickname, tcp_port)` 回调给上层。

### `core/peer_manager.py`
**整个项目的“大脑”**，把 TCP、UDP、消息队列粘起来，GUI 只跟它打交道。

```python
class PeerManager:
    def __init__(self):
        self.msg_queue = queue.Queue()      # 给 GUI 消费
        self.peers = {}                     # addr -> conn
        self.tcp = TcpPeer(...)
        self.udp = UdpDiscovery(...)        # 可选
    def start(self):
    def connect(self, host, port):
    def send(self, text):                   # 发给所有已连接节点
    def poll_messages(self):                # GUI 定时调用，返回列表
```

这样 `ui/app.py` 完全不知道 socket 的存在，只调 `manager.send()` 和 `manager.poll_messages()`。

### `ui/app.py`
纯界面层：布局、按钮事件、定时轮询队列。

```python
class ChatApp:
    def __init__(self, manager: PeerManager):
        self.manager = manager
        self._build_ui()
        self._poll()          # self.root.after(100, self._poll)
    def _build_ui(self):      # 聊天框、输入框、发送按钮、连接栏
    def _on_send(self):       # 取输入框 -> manager.send -> 清空
    def _poll(self):          # 从 manager.poll_messages 取消息显示
```

**tkinter 只在主线程碰**，这是作业里最容易出错的地方。

### `main.py`
只做装配，不写业务逻辑。

```python
from config import TCP_PORT, NICKNAME
from core.peer_manager import PeerManager
from ui.app import ChatApp
import tkinter as tk

def main():
    manager = PeerManager(port=TCP_PORT, nickname=NICKNAME)
    manager.start()
    root = tk.Tk()
    app = ChatApp(root, manager)
    root.mainloop()

if __name__ == "__main__":
    main()
```

## 三、线程与数据流

```
GUI 主线程
   │ 用户点发送
   ▼
PeerManager.send() ──► TcpPeer.send_to() ──► socket.sendall
                                               
接收方向：
socket.recv (接收线程)
   │ protocol.decode
   ▼
on_message 回调
   ▼
PeerManager.msg_queue.put()
   ▲
   │ root.after(100) 轮询
GUI 主线程取出并显示
```

记住三条规则：
1. **只有接收线程碰 socket.recv**；
2. **只有 GUI 主线程碰 tkinter**；
3. **两者之间只通过 `queue.Queue` 通信**。

## 四、启动与演示

```bash
python main.py
```

启动后先弹一个小窗口填昵称，点“开始聊天”才进主界面；端口完全不用传，后台自己找（从 `TCP_PORT=5000` 往后扫第一个空闲的，被占用就顺延到 5001、5002……）。真实端口显示在主窗口标题栏 `VeChat - 昵称 (端口 xxxx)` 上，发现阶段也会带着这个端口广播出去，所以对端不需要知道你占了哪个端口。

命令行参数都成了可选覆盖项，只在调试时用：

```bash
python main.py --nick alice      # 预设昵称窗口里的默认值
python main.py --port 5000       # 强制从这个端口开始试
```

两台机器各自 `python main.py` 填个昵称就行，3 秒内右侧列表自动出现对方；本机演示开两个终端也一样，第二个实例的端口会自动顺延，不会抢 5000。

## 五、建议的实现顺序

1. `config.py` + `protocol.py`，写个 `python -c` 小测试验证编解码；
2. `tcp_peer.py`，先用命令行 echo 跑通监听和连接；
3. `peer_manager.py`，把回调接到 `queue`；
4. `ui/app.py`，套上 tkinter，本机双实例互发；
5. `main.py` 装配，两台机器联调；
6. 最后加 `udp_discovery.py`，做自动发现加分。

## 六、可选加分模块（不影响主架构）

| 功能 | 放哪 | 说明 |
|---|---|---|
| 昵称/时间戳 | `protocol.py` | 消息体改成 JSON |
| 对称加密 | `core/crypto.py` | `Fernet` 加解密，`tcp_peer` 调用 |
| 多节点群聊 | `peer_manager.py` | 维护 `peers` 字典，收到消息转发给其他 conn |
| 在线列表 | `peer_manager.py` + `ui/app.py` | `on_peer_change` 回调刷新 Listbox |
| 日志 | `core/logger.py` | 记录连接、断开、异常 |

**核心建议**：文件可以少，但 `protocol / 传输 / 管理 / UI` 这四层边界一定要守住。作业答辩时，你能指着目录说“协议和传输解耦、GUI 和网络通过队列通信”，就已经比单文件堆代码高一个档次了。

## 七、UDP 自动发现的实际实现与联调要点

当前代码已经实现了自动发现 + 自动建链，答辩时可以直接对着下面几条讲：

1. **报文格式**：JSON，含 `magic`（`VECHAT_DISCOVERY`，用来过滤无关 UDP 包）、`node_id`（`uuid4().hex`，节点唯一标识，收到自己的包直接丢弃）、`nickname`、`tcp_port`。每 3 秒广播一次。
2. **在线判定**：`last_seen` 超过 10 秒没有刷新就判定离线，由清理线程回调 `on_peer_lost`。
3. **建链规则**：两端都在广播，若双方都主动连会产生两条 TCP 连接、消息收两遍。因此只让 `node_id` 字典序更小的一端拨号，另一端等对方连进来。
4. **广播目标**：`255.255.255.255` 只从默认网卡发出，所以在 `_resolve_targets()` 里额外加入了 `127.0.0.1`（同机双实例）和各网卡的定向广播，避免 VPN / VMware / Hyper-V 多网卡环境下漏发。定向广播的掩码前缀由 `config.py` 的 `BROADCAST_PREFIX` 控制（家用 /24 填 24，大网段填 16），还想额外往哪发就写进 `BROADCAST_TARGETS`。
5. **回调约定**：`on_peer_found(ip, nickname, tcp_port, node_id)`，`on_peer_lost` 同签名。`PeerManager` 统一包装成 `("peer_found" | "peer_lost" | "connected" | "connect_failed", ...)` 塞进 `event_queue`，UI 只认这四种事件。
6. **身份握手**：`node_id` 是发现阶段才拿到的，而 TCP 连接在对端看来只是一个随机源端口。所以拨号成功后立刻发一行 `\x01VECHAT_HELLO {"node_id":...}`，接收端解析后把 `node_id → conn` 记进 `_node_conns`，这行不显示在聊天区。单发送就靠这张表精确投递，找不到时再按 IP 兜底。
7. **单发 / 群发**：`PeerManager.send(text, target_node_id=None)`，`None` 走 `tcp.broadcast()` 发给所有已连接节点，传入 `node_id` 则只写那一条连接，返回成功送达的连接数。

联调注意（跨机器发现不了时按顺序排查）：

```text
1. 两台机器是否在同一网段：ping 得通、能互访；
2. Windows 防火墙是否放行入站 UDP 5100（专用网络即可）；
3. 是否装了 VPN / 虚拟机网卡：会抢走 255.255.255.255 的出口，此时靠定向广播兜底（前缀见 `BROADCAST_PREFIX`）；
4. 端口占用：发现端口从 5100 起，被占用或被拦截就顺延到 5101、5102（`DISCOVERY_PORT_SPAN`），三个候选端口会同时广播，两端即使落在不同端口也能互相发现；
5. 网段不是 /24：把 `config.py` 的 `BROADCAST_PREFIX` 改成实际前缀，或直接把广播地址填进 `BROADCAST_TARGETS`。

碰到 `PermissionError: [WinError 10013] 以一种访问权限不允许的方式做了一个访问套接字的尝试`（UDP `bind` 时报），说明本机不让你占这个端口，常见两类原因：

```text
① 端口落在系统保留段（Hyper-V / WSL / Docker 会预留一段）：
   netsh int ipv4 show excludedportrange protocol=udp
   命中就在 config.py 里把 DISCOVERY_PORT 改成保留段以外的端口；
② 安全软件拦了新的 exe（打包版第一次运行最容易触发）：
   把这个 exe 加进信任 / 放行列表，或临时退出安全软件再试。
```

程序不会因为这一条报错直接崩：三个候选端口全不可用时自动降级成"手动连接模式"，日志区提示"自动发现不可用"，此时填对方 `IP:端口` 点 Connect 照样能聊天、能单发。

本机双实例演示：

```bash
python main.py     # 第一个实例 → 5000
python main.py     # 第二个实例 → 自动顺延到 5001
```

启动后先在启动界面里填昵称。两个窗口 3 秒内右侧“在线用户”会出现对方，日志区依次打印“发现新用户 / 已自动连接”，无需再手动填 IP 点 Connect。发送框右边的下拉框默认是“群发”，切到“单发”后先在右侧列表里选中一个人再点 Send，消息只会写进那一条连接。

## 八、打包成 exe

```bash
pip install pyinstaller
pyinstaller --noconfirm --onefile --windowed --name VeChat main.py
```

- `--windowed` 会去掉控制台窗口，所以所有异常都必须自己接住并弹框提示，当前代码已经做了：TCP 端口全占不到会弹"启动失败"，UDP 发现端口被拦会降级并在聊天区提示，不会再出现 PyInstaller 那个 `Unhandled exception in script` 的白框。
- 打包版在别人电脑上第一次运行，Windows 防火墙会弹"是否允许访问网络"，选"专用网络"；如果被 360 / 电脑管家 / 火绒直接拦了 socket，表现就是上面那个 10013。
- 端口是运行时自己找的，所以**不需要**在任何机器上预先占端口；只要两边在同一个局域网且发现端口没被拦，就能自动互相看到。
