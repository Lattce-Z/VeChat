# VeChat

局域网加密聊天 + 文件传输，纯 Python 标准库 + `cryptography`，界面用 tkinter。

分四层：协议（JSON 行）→ 传输（TCP/UDP）→ 会话（握手/加密/文件）→ 界面，全部通过队列解耦。

## 功能

- **持久好友列表**：左侧列表显示上次连过的联系人（`settings.json` 的 `contacts`），关机重开、对方离线都还在，点一下即可按保存的地址重连；只有握手成功的对端才会进入好友表。
- **UDP 自动发现（可选，默认关闭）**：左侧「UDP 自动发现」开关，打开后才广播扫描同网段新设备；关掉只显示好友，不打扰、也不暴露自己。
- **端到端加密**：每次建链生成临时 X25519 密钥对并交换公钥，HKDF-SHA256 派生双向 AES-256-GCM 密钥；聊天和文件块全部加密。
- **持久身份 + 指纹核对**：每个昵称一份长期 Ed25519 身份密钥（`identity.json`），握手时签名绑定身份与本次会话公钥；会话指纹 = 双方身份公钥的哈希，双方一致且**重连、重启都不变**。顶部“核对指纹”可查看分组指纹并复制。
- **TOFU 变更告警**：首次连接自动记录对方身份（`settings.json` 的 `trusted_fingerprints`）；之后同一 `node_id` 换身份会被拒绝并弹窗告警，确认后才信任并重连。
- **多会话**：左侧好友列表，每个联系人一个独立会话（各自历史、未读计数）；支持群发给所有已连接会话。
- **文件传输**：无需共享文件夹，按 64 KiB 分块传输，接收端做 sha256 校验，自动保存到应用目录下的 `received_files/`，重名自动加序号。
- **昵称持久化**：`settings.json` 记住上次昵称（应用目录，不可写时退回 `%APPDATA%/VeChat`）。

## 目录结构

```
VeChat/
├── main.py                 # 入口：解析参数、装配 UI 与 PeerManager
├── config.py               # 常量 + app_dir()
├── requirements.txt        # cryptography>=42
├── VeChat.spec             # PyInstaller 打包配置
├── core/
│   ├── protocol.py         # 纯编解码：JSON 行信封（hello / enc）
│   ├── crypto.py           # X25519 + HKDF + AES-GCM、Ed25519 身份签名、指纹
│   ├── identity.py         # 长期身份：每个昵称一份 Ed25519 密钥 + 稳定 node_id
│   ├── session.py          # 一条 TCP 连接的全部状态：握手、收发、文件
│   ├── tcp_peer.py         # 纯传输：监听、accept、拨号（不含业务）
│   ├── udp_discovery.py    # 无状态发现传感器
│   ├── peer_manager.py     # 唯一节点表 + 唯一会话表 + 事件队列
│   ├── files.py            # 文件名净化、重名避让、.part 文件
│   └── settings.py         # settings.json 读写（原子写、失败降级）
├── ui/
│   ├── app.py              # 主界面：联系人 / 会话 / 手动连接 / 文件
│   └── setup.py            # 启动前的昵称窗口
├── android/                # Android 客户端（独立 Gradle 工程，协议与 core/ 对齐）
└── tests/                  # 单元测试（不依赖 tkinter）
```

## Android 客户端

`android/` 是与桌面端协议逐字节对齐的 Android 客户端源码（Java，minSdk 26，BouncyCastle 提供 Ed25519/X25519），与桌面端共用同一套 `hello` 签名、HKDF 方向分配、AES-GCM 和指纹算法。

- 版本与改动记录见 [`android/README-Android.md`](android/README-Android.md)；
- 构建：`cd android && ./gradlew :app:assembleDebug`（需要 JDK 17 + Android SDK 34）；
- 跨语言一致性测试：`cd android && ./gradlew :app:testDebugUnitTest`；
- 测试向量由桌面端生成：`python android/tools/gen_testvectors.py`。

Android 端的广播发现受 AP 隔离 / 跨子网影响，除 UDP 广播外还提供「扫描本网段」和手动 `IP:端口` 连接；桌面端无需为此改动。

## 快速开始

```bash
python -m venv venv
venv/Scripts/python.exe -m pip install -r requirements.txt
venv/Scripts/python.exe main.py
```

启动后先填昵称，进入主界面：

1. 左侧是**好友列表**：上次握手成功的人都在，状态“在线/离线/已连接”，✓ 表示已信任身份；
2. 想找同网段的新设备，先勾上左下「UDP 自动发现」（默认关闭），约 3 秒出现“在线”条目；**选中某人点“连接”** 才建立会话；
3. 双方状态变“已连接”，顶部显示**相同的会话指纹**；
4. 点顶部“核对指纹”弹出分组指纹（如 `8F54 C92D 4E65 E0A8`）和对方身份指纹，可复制后通过电话/当面核对；
5. 输入框发给当前选中的联系人；勾选“群发”则发给所有已连接会话；
6. “发送文件”只对已连接联系人可用，接收方自动保存并提示路径。

命令行参数（调试用，均可选）：

```bash
venv/Scripts/python.exe main.py --nick alice   # 预设昵称（覆盖 settings.json）
venv/Scripts/python.exe main.py --port 5000    # 从这个 TCP 端口开始试
```

离线安装 `cryptography`（目标机没有网络时）：

```bash
pip download cryptography -r requirements.txt --only-binary=:all: -d wheels
pip install --no-index --find-links wheels -r requirements.txt
```

`cryptography` 提供 abi3 wheel，不需要 Rust / MSVC。

### 数据文件位置

| 文件 | 位置 |
|---|---|
| `settings.json` | 应用目录（源码运行 = 项目根目录）；不可写时 `%APPDATA%/VeChat/settings.json` |
| `identity.json` | 同 `settings.json` 所在目录；**长期身份私钥，不要外传，也不要提交到 Git** |
| `received_files/` | 应用目录（打包后与 exe 同级） |
| 发送中的半成品 | `received_files/xxx.part`，完成或失败后删除 |

`settings.json` 除昵称外还保存：`trusted_fingerprints`（已信任的对方身份）、`contacts`（好友地址，跨重启保留）、`udp_discovery`（自动发现开关，默认 `false`）。

## 协议

每行一个 JSON 对象，UTF-8，`\n` 结尾；`ensure_ascii=True`，所以整行 ASCII，中文昵称/文件名安全；二进制一律 base64。

握手前只接受明文 `hello`：

```json
{"type":"hello","version":2,"node_id":"...","nickname":"小明","tcp_port":5000,
 "public_key":"<base64 32B X25519 会话公钥>",
 "identity_key":"<base64 32B Ed25519 身份公钥>",
 "signature":"<base64 Ed25519 签名>"}
```

签名内容固定为 `"vechat/hello/v2|" + node_id + "|" + 会话公钥原始字节`，对端用 `identity_key` 验签：既证明确实持有该身份私钥，也把身份和本次会话公钥绑在一起，替换公钥会导致验签失败。

握手后只接受密文外壳：

```json
{"type":"enc","nonce":"<base64 12B>","data":"<base64 AES-GCM 密文+tag>"}
```

`enc` 解密后的内部消息：

| type | 字段 |
|---|---|
| `chat` | `text`, `ts` |
| `file_begin` | `file_id`, `name`, `size` |
| `file_chunk` | `file_id`, `seq`, `data`(base64) |
| `file_end` | `file_id`, `sha256` |
| `file_abort` | `file_id`, `reason` |

校验规则：版本不符、自连（`node_id` 等于自己的）、缺公钥/身份公钥、公钥长度不是 32 字节、签名缺失或验签失败 → 关闭连接并报 `handshake_failed`；握手超时 5 秒（`HELLO_TIMEOUT`）；单行上限 256 KiB（`protocol.MAX_LINE`）。

### 加密细节

1. 每个会话生成一对临时 X25519 密钥（不落盘）；
2. 握手交换公钥后 `ECDH` 得到共享密钥，共享密钥全零（低阶点）直接拒绝；
3. `HKDF-SHA256(length=64, salt=排序后的双方 node_id, info=b"vechat/session/v1")`；
4. 按 `node_id` 字典序分配方向：小的发 `okm[:32]`、收 `okm[32:]`，大的相反 —— 两个方向不用同一把 key，避免 nonce 复用；
5. `AES-256-GCM`，`nonce` 每次随机 12 字节，AAD 固定 `VECHAT-ENC-V1`；
6. **会话指纹** = 双方 Ed25519 **身份公钥**排序后一起 sha256，取前 16 个 hex 字符，双方算出来相同、重连/重启不变，供人工比对；
7. **身份指纹** = 对端身份公钥单独 sha256 前 16 位，用于 TOFU 首次信任与变更检测。

### 身份与 TOFU

- `identity.json` 按昵称保存一份 Ed25519 私钥与稳定 `node_id`；删掉它等于换身份（会触发对方告警）。
- 首次与某 `node_id` 握手成功时，把对方身份公钥写入 `settings.json` 的 `trusted_fingerprints`，事件带 `first_seen=true`。
- 之后同一 `node_id` 的身份公钥不一致 → 发 `fingerprint_changed` 事件、关闭会话、不建立连接；UI 弹窗列出新旧指纹，确认后才 `trust_peer` 并重连。
- 同一台机器开两个实例请用**不同昵称**：身份按昵称区分，同昵称会共享 `node_id`，双方会把对方当“自己”拒掉。

### 会话与重复连接

- 拨号方连上后立即发 `hello`，接受方收到后回发自己的 `hello`，双方派生密钥后进入 ready；
- 同一 `node_id` 出现第二条 ready 会话时才裁决：**保留由 node_id 较小一方拨出的那条**，另一条静默关闭（不误报 `disconnected`）；
- 出站拨号用 `_pending`（IP+端口）和 `_connecting`（node_id）防双击；入站连接自动接受（这不是“上线即自动连接”——主动建链仍必须由用户点击）。

## 文件传输

发送端：

- 只接受普通文件（拒绝目录），单文件上限 2 GiB（`MAX_FILE_SIZE`）；
- 文件名先净化再发送；
- 64 KiB 一块，逐块 base64 + sha256，最后发 `file_end`；
- 进度事件节流到 0.1 秒一次；失败或断线发 `file_abort`。

接收端：

- 净化文件名：两种斜杠都当路径分隔符（`../../etc/passwd` → `passwd`）、去掉控制字符和 `<>:"/\\|?*`、去首尾空格和尾部点、Windows 保留名（`CON`/`NUL`/`COM1`…）前加 `_`、超长截断但保留扩展名；
- 在 `received_files/` 下用 `xb` 打开 `最终名.part`，用 `name`、`name (1).ext`… 避开重名；
- 校验 chunk 顺序、base64、声明大小，任何异常立即中止并删除 `.part`；
- `file_end` 时比对大小与 sha256，一致后 `os.replace` 原子改名；
- 同一条会话最多同时接收 4 个文件（`MAX_ACTIVE_INCOMING`）。

## 线程模型

```
Tk 主线程 ── 每 100ms 轮询 manager.poll_events()
     ▲                     │
     │  event_queue        ├── 发现线程（UDP 收包）→ peer_found/lost
     │                     ├── accept/接收线程（Session）→ message/file_*
     └─────────────────────┴── 拨号/发送文件 worker → connecting/connected/file_*
```

- 网络线程只 `put` 事件，绝不碰控件；
- 会话内所有发送共用一把 `send_lock`，锁只覆盖单次 `sendall`，聊天可以插在文件块之间；
- `disconnect` / 拨号 / 发送文件都在 worker 线程执行，UI 不阻塞。

## 安全边界（务必阅读）

- **TOFU 不是证书体系**：首次接触时没有可信目录，仍可能被 MITM；只有在可信渠道核对过指纹之后，后续替换才会被发现。
- 攻击者若使用**全新的 `node_id`** 冒充“新联系人”，TOFU 会把它当第一次见面并自动信任——这类冒充只能靠人工核对身份指纹识破。
- 会话密钥是临时 X25519（前向保密），但**身份私钥落盘**：`identity.json` 泄露 = 可冒充你的身份；请勿提交、拷贝给他人。
- AEAD 保证机密性与完整性，**不防重放**（重放窗口受 TCP 连接约束，后续可加序号 + AAD）。
- `settings.json` 存昵称与已信任的对方身份公钥（`trusted_fingerprints`），不存自己的私钥。

## 打包

```bash
venv/Scripts/python.exe -m PyInstaller --noconfirm VeChat.spec
```

- `upx=False`（见 `VeChat.spec`）：UPX 压缩可能破坏 `cryptography` 的 Rust DLL；
- PyInstaller 6 通常能自动收集 `cryptography`；若运行时报 `ModuleNotFoundError: cryptography.hazmat.bindings._rust`，在 spec 的 `hiddenimports` 里加上该模块后重打包；
- 打包后 `received_files/`、`settings.json`、`identity.json` 在 exe 同级；若 exe 放在 Program Files 这类只读目录，配置和身份自动回退到 `%APPDATA%/VeChat`。

## 测试

```bash
venv/Scripts/python.exe -m unittest discover -s tests -t . -v
```

覆盖：settings 往返/损坏回退、已信任身份存取、协议编解码与非法报文、密钥派生/加解密/指纹/低阶点、Ed25519 签名与验签、身份文件持久化与损坏重建、文件名净化与重名、`.part` 清理。测试不 import tkinter。

## 故障排查

1. **看不到新设备**：先勾选左下「UDP 自动发现」（默认关闭）；关闭时只显示好友。仍看不到就确认同一网段、能互 ping；Windows 防火墙放行入站 **UDP 5100**；有多网卡/VPN 时靠定向广播兜底（`BROADCAST_PREFIX` 改成实际前缀，或把广播地址写进 `BROADCAST_TARGETS`）。
2. **UDP 端口被系统保留**：`netsh int ipv4 show excludedportrange protocol=udp`，命中就把 `config.DISCOVERY_PORT` 改到保留段之外；程序会顺延 `DISCOVERY_PORT_SPAN` 个端口，仅绑定一个收包，三个端口都会广播。
3. **`PermissionError [WinError 10013]`**：端口被保留或被安全软件拦截；三个候选都不可用时降级为“手动连接模式”，左侧填对方 `IP:端口` 仍可用。
4. **列表能看到对方但“连接”失败**：检查对方 TCP 入站是否被防火墙拦截（端口显示在窗口标题和联系人行上，运行时自动从 5000 顺延）。
5. **提示“身份指纹变化”**：对方重装/删了 `identity.json`，或有人中间人替换。确认是对方本人后再点“是”；不确定就断开，用可信渠道核对身份指纹。
6. **同机双实例互相看不见/连不上**：两个实例用了同一昵称 → 共享 `node_id`，会被当自连拒绝；改用不同昵称。

## 与旧版的区别

- 删除了“发现即自动连接”，改为联系人列表 + 手动连接；
- UDP 自动发现改为默认关闭的开关，不再一启动就广播；
- 联系人列表升级为持久好友/信任列表（`settings.json` 的 `contacts`），关机不清空；
- 删除了 `\x01VECHAT_HELLO` 身份行（现在由 JSON `hello` 信封承担握手与公钥交换）；
- 删除 `_node_conns` / `_hello_sent` / `_dialed` 三套连接记账，统一到 `Session`；
- `pretocol.py`（拼写错误）替换为 `protocol.py`，纯文本行改为 JSON 行。
