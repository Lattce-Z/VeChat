# VeChat 重构与功能扩展计划

## Context

`task.md` 提出 5 项待办：加 `.gitignore` 并提交当前版本、整理混乱且重复的实现、把“发现即自动连接”改为“列表中选择对象手动连接”、给每个会话加加密（每连一个新对象生成密钥对并交换公钥）、加无文件夹的分块文件传输。

现状（已核实）：仓库 0 次提交，4383 个文件被 staged，其中 4349 个来自 `venv/`、14 个来自 `build/`、`dist/VeChat.exe`（11 MB）、约 2079 个 `.pyc`；没有 `.gitignore`、`requirements.txt`、测试。核心代码存在明显的重复：`UdpDiscovery._peers` 与 `PeerManager._peers` 两套节点表、`_node_conns`/`_dialed`/`_hello_sent` 三套连接记账、自动/手动两条建链路径、`tcp_peer.py` 重复 import、`pretocol.py` 拼写错误、`decode_line`/`RECV_BUFFER`/`connected_count`/`conns()` 等死代码。协议是纯文本行 + 特殊 hello 行，无法承载加密与文件分块。

目标：在保留现有四层结构（protocol / 传输 / manager / UI）和 UDP 发现、TcpPeer 端口扫描、SetupScreen、queue+`root.after` 轮询这些可复用部分的前提下，整理核心并落地加密和文件功能。

## 已确认的决策

- 加密：使用 `cryptography` 包（X25519 临时密钥 ECDH + HKDF-SHA256 + AES-256-GCM）。当前 venv 未安装，需加入 `requirements.txt` 并安装。
- 界面：按联系人分会话——左侧联系人列表显示状态，选中某人只看该会话；输入框发给选中联系人；保留“群发”发给所有已连接会话。
- 文件：自动保存到**应用所在目录下新建的文件夹**（打包后为 exe 同级，源码运行为项目根目录），重名自动加序号，显示保存路径和进度。
- 用户名：用 JSON 文件持久化（`settings.json`），启动时的昵称窗口自动填入上次的用户名，进入主界面后保存。优先放在应用目录；该目录不可写（如装在 Program Files）时退回 `%APPDATA%/VeChat/settings.json`。

---

## 第 0 步：产出本计划

把本计划内容写入 `d:\_project\python_project\VeChat\plan.md`（用户要求的交付物）。

## 第 1 步：Git 卫生（task 1）

新建 `.gitignore`，内容至少包含：`__pycache__/`、`*.py[cod]`、`venv/`、`.venv/`、`build/`、`dist/`、`received_files/`、`settings.json`、`*.part`、`*.log`、测试缓存、`.idea/`、`.vscode/`、`Thumbs.db` 等。**不要**忽略 `VeChat.spec`。

由于没有任何提交，用索引操作取消跟踪：

```bash
cd d:/_project/python_project/VeChat
git rm -r --cached .
git add .gitignore README.md config.py main.py VeChat.spec task.md core ui
git status --short          # 应只剩约 15 个源文件
git ls-files | wc -l
git commit -m "chore: initial snapshot of VeChat with .gitignore"
```

`venv/`、`build/`、`dist/`、`__pycache__/`、`.pyc` 不入库；`task.md` 作为任务说明一并提交。后续每一步单独提交。

## 第 2 步：依赖与配置

- 新增 `requirements.txt`：`cryptography>=42.0`。
- 安装并验证：`venv/Scripts/python.exe -m pip install -r requirements.txt`，再 `venv/Scripts/python.exe -c "import cryptography; print(cryptography.__version__)"`。cryptography 提供 abi3 wheel，无需 Rust/MSVC；离线可用 `pip download ... --only-binary=:all:` 后 `--no-index --find-links` 安装。
- `config.py`：保留 `TCP_PORT`、`DISCOVERY_PORT`、`ENCODING`、`NICKNAME`、`BROADCAST_TARGETS`、`BROADCAST_PREFIX`、`DISCOVERY_PORT_SPAN`；删除未用的 `RECV_BUFFER`。新增：
  - `PROTOCOL_VERSION = 1`、`DISCOVERY_TIMEOUT = 10.0`、`HELLO_TIMEOUT = 5.0`
  - `FILE_CHUNK_SIZE = 64 * 1024`、`FILE_RECV_DIR = "received_files"`、`MAX_FILE_SIZE = 2 GiB`、`MAX_FILENAME_LEN = 128`、`MAX_ACTIVE_INCOMING = 4`、`FILE_PROGRESS_INTERVAL = 0.1`
  - `SETTINGS_FILE = "settings.json"`
  - `app_dir() -> Path`：`sys.frozen` 时返回 `Path(sys.executable).parent`，否则 `Path(__file__).parent`（文件接收目录和打包后路径都靠它）。

## 第 2b 步：用户名 JSON 持久化（`core/settings.py`，新建）

- 数据结构（一个文件只存配置）：`{"nickname": "..."}`；保留字段扩展空间，读取时忽略未知键、缺失键用默认值。
- `settings_path() -> Path`：优先 `app_dir()/settings.json`；若应用目录不可写则 `Path(os.environ.get("APPDATA") or Path.home()) / "VeChat" / "settings.json"`（目录不存在则创建）。
- `load_settings() -> dict`：文件不存在/JSON 损坏/类型不对时返回 `{}`，绝不抛异常打断启动。
- `save_settings(data: dict) -> bool`：合并写入（先读旧值再更新），原子写（临时文件 + `os.replace`），写失败返回 False 并在界面提示，不影响聊天。
- 不保存任何密钥或会话数据；只有昵称这类非敏感配置。
- `main.py` 启动流程：`load_settings()` 取出 `nickname` 作为 `SetupScreen` 默认值（优先于 `--nick`/`NICKNAME`；命令行 `--nick` 仍可覆盖），用户确认后 `save_settings({"nickname": nick})`。
- 测试 `tests/test_settings.py`：临时目录下写入→读取往返、损坏 JSON 返回空、`save_settings` 保留已有键、文件不存在不报错（通过 monkeypatch/参数注入路径函数，避免污染真实配置）。

## 第 3 步：协议层（`core/pretocol.py` → `core/protocol.py`）

删除 `pretocol.py`，新建 `core/protocol.py`，纯编解码、不碰 socket/加密/UI：

- 每行一个 JSON 对象，UTF-8，`\n` 结尾；`ensure_ascii=True` 保证整行 ASCII（昵称/文件名含中文也安全）；二进制一律 base64。
- `encode(env: dict) -> bytes`；`decode_line(line: bytes) -> dict`：限制行长 `MAX_LINE = 256 KiB`，校验是 dict 且有字符串 `type`，失败抛 `ProtocolError`。
- 消息类型：
  - 明文仅握手：`{"type":"hello","version":1,"node_id","nickname","tcp_port","public_key":<base64 32B X25519 公钥>}`
  - 加密外壳：`{"type":"enc","nonce":<base64 12B>,"data":<base64 AES-GCM 密文+tag>}`
  - `enc` 内部：`chat{text,ts}`、`file_begin{file_id,name,size}`、`file_chunk{file_id,seq,data}`、`file_end{file_id,sha256}`、`file_abort{file_id,reason}`
- 规则：握手前只接受 `hello`；握手后只接受 `enc`；版本不符、自连（`node_id == self.node_id`）、缺公钥一律关闭会话并报 `handshake_failed`。聊天内容里不再带昵称，接收方用会话绑定的昵称。
- 测试 `tests/test_protocol.py`：hello/chat/enc 往返、中文昵称、超长行、非法 JSON、缺 `type`。

## 第 4 步：传输与发现瘦身

**`core/tcp_peer.py`**：缩成纯传输层，删除 `tcp_peer.py:1-11` 的重复 import 和接收逻辑。只保留：
- `__init__(port, on_accept)`、`start_listen(span=100)`（沿用现有端口扫描与 Windows `SO_EXCLUSIVEADDRUSE`）、`connect_to(host, port, timeout=3) -> socket`（不再发 hello、不再登记）、`close()`。
- 删除 `_conns`、`_recv_loop`、`send_to`、`broadcast`、`send_hello`、`is_connected`、`connections`、`conns`、`close_all`。连接生命周期交给 Session。

**`core/udp_discovery.py`**：变成无状态“发现传感器”：
- 广播报文保留 `{magic,node_id,nickname,tcp_port}`；`node_id` 改由 `PeerManager` 生成后传入（发现失败时也要有）。
- 删除 `_peers`、`_cleanup_loop`、`peers()`、`on_peer_lost`；收到包只回调 `on_peer_seen(node_id, ip, nickname, tcp_port)`。
- 保留 `_bind_recv` 端口顺延、`_resolve_targets` 定向广播、3 秒广播、`stop()`。
- 节点超时/离线判断移到 `PeerManager` 的 housekeeping 线程（按 `last_seen > DISCOVERY_TIMEOUT`），但**有活跃会话的节点不判离线**。

## 第 5 步：加密层（`core/crypto.py`，新建）

- `generate_keypair() -> X25519PrivateKey`、`public_key_b64(priv)`、`parse_public_key(b64)`（严格 base64、必须 32 字节）。
- `derive_keys(priv, peer_pub, self_id, peer_id) -> (send_key, recv_key)`：
  - `shared = priv.exchange(X25519PublicKey.from_public_bytes(peer_pub))`；`shared` 全零则拒绝（低阶点）。
  - `salt = "|".join(sorted([self_id, peer_id]))`，`HKDF(SHA256, length=64, salt=salt, info=b"vechat/session/v1")`。
  - 按 node_id 排序分配方向密钥：`self_id < peer_id` 时 `send=okm[:32], recv=okm[32:]`，否则交换。用双方向密钥避免跨方向 nonce 复用与反射攻击，成本为零。
- `encrypt(key, inner) -> dict`：`json.dumps(ensure_ascii=True)` → `AESGCM(key).encrypt(os.urandom(12), plaintext, aad=b"VECHAT-ENC-V1")` → `{"type":"enc","nonce":...,"data":...}`。
- `decrypt(key, env)`：严格 base64，`InvalidTag` 视为会话关闭原因 “decrypt failed”。
- `fingerprint(peer_pub) -> sha256 hex[:16]`，UI 显示供人工比对。
- 安全边界：公钥未经身份认证，存在 LAN MITM；README 如实说明，只提供指纹比对，不宣称身份认证。AEAD 保证完整性与机密性，不防重放（后续可用序号+AAD）。
- 测试 `tests/test_crypto.py`：双向密钥互为收发、A→B 加解密、错密钥报 `InvalidTag`、非法/错误长度公钥、指纹稳定、全零共享密钥拒绝。

## 第 6 步：会话层（`core/session.py`，新建）

`Session` 持有一条 TCP 连接及其全部状态，根除重复记账：

- 字段：`conn`、`addr`、`is_dialer`、握手后得到的 `node_id/nickname/tcp_port`、`private_key/public_key_b64/peer_public_key`、`send_key/recv_key`、`fingerprint`、`ready/closed`、`send_lock`、`helloSent`、`incoming_files: dict[file_id, IncomingFile]`。
- 方法：`start_recv()`（单接收线程）、`send_hello_if_needed()`、`send_encrypted(inner) -> bool`（加密+发送，仅 `sendall` 持锁，聊天和文件块可交错）、`_recv_loop()`（`makefile("rb")` + `readline(MAX_LINE+1)`，解析后路由）、`_on_hello()`（校验并派生密钥，标记 ready，取消握手超时）、`close(reason)`（幂等，先 `shutdown(SHUT_RDWR)` 再 `close`，以解除 Windows 上阻塞的 `readline`）。
- 回调（均在网络线程调用，禁止碰 Tk）：`on_ready`、`on_chat`、`on_file_*`、`on_closed`。
- 握手：建 Session 即生成 X25519 密钥对；拨号方连上后立即发 hello；接受方收到 hello 后回发自己的 hello；双方拿到对端公钥与两个 node_id 后派生密钥并 ready。超过 `HELLO_TIMEOUT` 未完成 → 关闭并报 `handshake_failed`。
- **重复连接处理（需修正对称拨号规则）**：单条连接总是保留；只有同一 `node_id` 出现第二条 ready 会话时才裁决——保留“被 node_id 较小一方拨出”的那条，关闭另一条；双方规则对称。这样手动连接无论由较大还是较小 node_id 发起都能成功。发出方向另用 `_connecting: set[node_id]` / `_pending: set[(ip,port)]` 防双击。关闭落败会话时不要误报 `disconnected`（仅当它是该 node_id 的注册会话时才报）。

## 第 7 步：`PeerManager` 重写

单一数据源与结构化事件：

- 字段：`_peers: dict[node_id, PeerRecord{node_id,nickname,ip,tcp_port,last_seen,online}]`（唯一节点表）、`_sessions: dict[node_id, Session]`、`_connecting`、`event_queue`。删除 `_node_conns`、`_hello_sent`、`_dialed`、`_conn_for_node` 的 IP 兜底、`msg_queue` 文本格式、`auto_connect`。
- 公开 API：
  - `start()->port`、`stop()`、`node_id` 属性
  - `connect(host, port)`、`connect_peer(node_id)->bool`、`disconnect(node_id)` —— 均异步（拨号/关闭在 worker 线程），不在 Tk 线程做阻塞网络操作
  - `send(text, node_id=None) -> list[node_id]`（`None` 群发给所有 ready 会话，返回实际送达列表）
  - `send_file(path, node_id) -> bool`（后台线程）
  - `peer_list() -> list[dict]`（`node_id,nickname,ip,tcp_port,online,state:online|connecting|connected|offline,encrypted,fingerprint`）
  - `poll_events() -> list[dict]`
- 事件 schema（全部 dict）：`discovery_ready`、`discovery_failed`、`peer_found`、`peer_updated`、`peer_lost`、`connecting`、`connected`（含 fingerprint/encrypted）、`connect_failed`、`handshake_failed`、`disconnected`、`message{direction,node_id,nickname,text,ts,broadcast}`、`file_begin`、`file_progress`、`file_complete{path,ok,error}`。
- 生命周期：入站连接**自动接受**（否则对方手动连接无法建立，这不是“上线即连接”）；只有出站拨号必须用户触发。TCP 断开必须发 `disconnected` 并清理会话与文件；UDP 超时只把状态置 offline，不删除联系人。
- `main.py` 基本不变（装配 + 关闭处理），`PeerManager` 构造签名保持兼容。

## 第 8 步：界面重做（`ui/app.py`）

```
+----------------------+--------------------------------------+
| 联系人 Listbox        | 昵称 | 状态 | 已加密 指纹           |
| [连接] [断开]         +--------------------------------------+
| IP [___]:[___] [手动] | ScrolledText（当前联系人会话）        |
+----------------------+--------------------------------------+
| [输入____] [发送] [发送文件] [x]群发                          |
+-------------------------------------------------------------+
| 状态栏 / 文件传输进度 Progressbar                              |
+-------------------------------------------------------------+
```

- 联系人行：`昵称 [在线|连接中|已连接|离线] ip:port`；保留 `_rows/_row_index/_selected_node_id`，按快照差异**原地增删改**，不要每 100 ms 重建整个 Listbox，选中项按 node_id 恢复。
- 会话：`_conversations: dict[node_id, list]`，条目含 kind/方向/文本/时间；切换联系人时清空聊天框重渲染该联系人的历史；非当前联系人的新消息累加未读并在行上显示 `(N)`。
- 按钮：`连接`/`断开` 作用于选中联系人；保留手动 IP:端口 作为次要入口；`发送` 要求选中且已连接；`发送文件` 用 `filedialog.askopenfilename`（只选文件），仅选中已连接时可用；`群发` 复选框 → `manager.send(text, None)`。
- 顶部显示选中联系人状态与 `已加密 指纹 xxxx`；系统提示（发现、连接失败、握手失败、文件保存路径）写入对应会话。
- 线程：沿用 `root.after(100, self._poll)` + 队列；网络/文件/加密线程只写事件队列，绝不碰 Tk；连接不再同步阻塞 UI。
- 用户名：`main.py` 从 `settings.json` 读取上次昵称作为 `SetupScreen` 默认值，进入主界面时保存；`ui/setup.py` 本身无需改动（默认值由 `main.py` 传入）。
- 新增空文件 `ui/__init__.py`。

## 第 9 步：文件传输

发送（`PeerManager.send_file` 起后台线程）：
- 校验 `stat.S_ISREG`（拒绝目录）且 `size <= MAX_FILE_SIZE`；`file_id=uuid4().hex`，文件名 `sanitize_filename(basename(path))`。
- 发 `file_begin{file_id,name,size}`；按 `FILE_CHUNK_SIZE=64 KiB` 读取，逐块计算 sha256、base64 后发 `file_chunk{file_id,seq,data}`（seq 从 0 递增）；最后发 `file_end{file_id,sha256}`。
- 进度事件节流（`FILE_PROGRESS_INTERVAL=0.1s`）；异常/断线时尝试 `file_abort` 并发失败事件。聊天可插入文件块之间（`send_lock` 只覆盖单次 `sendall`）。

接收（`Session` 的接收线程维护 `IncomingFile`）：
- `file_begin`：校验 file_id/name/size、并发数与总量；`sanitize_filename`（规范化两种斜杠、去掉控制字符与 `<>:"/\|?*`、去首尾空格与尾部点、Windows 保留名加 `_`、按长度截断保留扩展名）；在 `app_dir()/received_files/` 下用 `"xb"` 打开 `最终名.part`，用 `name`、`name (1).ext`… 预留不冲突的最终路径。
- `file_chunk`：file_id 未知、seq 不连续、base64 非法、超过声明大小时 abort；否则写入并更新 sha/进度。
- `file_end`：校验 `received == size` 且 sha256 一致；`os.replace(part, final)` 原子改名；发 `file_complete{path}`。
- 断线/abort：关闭句柄、删除 `.part`，发失败事件。不支持文件夹；远程传来的“目录名”一律净化为文件名。
- 测试 `tests/test_files.py`：`../../etc/passwd`、`CON`、`a<b>c.png`、尾部点/空格、超长名；重名序列 `a.txt` / `a (1).txt` / `a (2).txt`。

## 第 10 步：文档与打包

- 重写 `README.md` 中过时段落：新文件结构（`protocol/crypto/session/settings`）、去掉自动连接与 `\x01VECHAT_HELLO` 描述、补充 JSON 信封/握手/AES-GCM/指纹与 MITM 说明、手动连接与会话界面、群发、文件传输与 `received_files/` 位置、`settings.json` 用户名持久化（应用目录或 `%APPDATA%/VeChat`）、依赖安装与离线 wheel、故障排查（UDP 5100、TCP 入站、端口顺延）。
- `VeChat.spec` 保持入库；`cryptography` 通常由 PyInstaller 6 + hooks-contrib 自动收集，若 `build/VeChat/warn-VeChat.txt` 缺 `cryptography.hazmat.bindings._rust` 再加 `hiddenimports`；建议 `upx=False` 避免 UPX 破坏加密 DLL。构建：`venv/Scripts/python.exe -m PyInstaller --noconfirm VeChat.spec`。
- 测试命令：`venv/Scripts/python.exe -m unittest discover -s tests -t . -v`；测试不得 import tkinter。

## 实施顺序

1. 写 `plan.md` → 2. `.gitignore` + 初始提交 → 3. `requirements.txt` + 安装 + `config.py` → 4. `settings.py` + 用户名持久化（改 `main.py`）→ 5. 协议层（与传输层需一起改导入）→ 6. 传输/发现瘦身 → 7. `crypto.py` → 8. `session.py` → 9. `peer_manager.py`（8、9 一起）→ 10. UI 会话/手动连接 → 11. 文件传输 → 12. README/spec/测试 → 13. 端到端验证。建议每步一提交。

## 验证

本机双实例：
```bash
venv/Scripts/python.exe main.py --nick alice
venv/Scripts/python.exe main.py --nick bob
```
1. 约 3 秒内双方列表出现对方且为“在线”，**不自动连接**。
2. 选人点“连接”：双方变“已连接”，无 UI 卡顿，双方显示相同指纹；点击期间界面不冻结。
3. 双向聊天只出现在对应联系人会话；切换联系人能看到各自历史与未读计数。
4. 开第三个实例，群发，两人都收到。
5. 发送约 5 MB 二进制和中文名文件：进度条正常，保存在 `received_files/`，哈希一致；重名自动加序号。
6. 恶意文件名 `..\..\x.txt` 被净化；API 拒绝目录。
7. 传输中断开：接收方删除 `.part` 并报失败，发送方也报失败。
8. 双方几乎同时点“连接”：只保留一条会话，消息不重复，且无论谁先发起都能连上。
9. 用户名持久化：首次填 alice 进入主界面后关闭重开，昵称窗口默认已是 alice；把 `settings.json` 改成损坏 JSON 再启动仍能正常进入（回退默认昵称）。
10. 单元测试全绿；`python -m PyInstaller` 能产出可运行 exe，并在 exe 同级写 `received_files/` 和 `settings.json`（应用目录不可写时验证回退到 `%APPDATA%/VeChat`）。

## 风险

- 文本/二进制模式：协议整行 ASCII、二进制 base64；统一用 `makefile("rb")` + `readline` 限长，避免换行转换与内存无界。
- 离线安装 cryptography：用 abi3 wheel；启动时导入失败要弹框提示，否则无法满足加密需求。
- 同时连接：单连接保留 + 冲突时“较小 node_id 拨出者胜出”，并加 `_connecting/_pending` 防双击。
- 文件残留：`.part` + `os.replace`，失败/断线删除。
- 打包目录只读（Program Files）：接收目录不可写时在 UI 明确报错。
- 安全边界：无身份认证，存在 MITM；只提供指纹比对并在 README 说明。
