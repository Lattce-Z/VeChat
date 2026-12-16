# VeChat Android 0.6.0

云端（Ubuntu 22.04 + cmdline-tools + Gradle 8.7 + JDK 17）构建，与桌面端 `core/` 协议逐字节对齐。

## 已验证（在云端真实跑过）

- `./gradlew :app:assembleDebug` 产出 3.2 MB APK，`aapt2 dump badging` 校验通过
- `./gradlew :app:testDebugUnitTest` 10 个用例全绿，其中 8 个是跨语言一致性测试，向量由桌面端 `core/crypto.py` 生成：
  - Ed25519 身份公钥、X25519 会话公钥：同种子 → 同公钥
  - hello 签名：同输入 → 同 64 字节（Ed25519 确定性签名）
  - HKDF 派生：alice 的 send 等于 bob 的 recv，方向分配没搞反
  - AES-GCM：Python 产出的密文能在 Kotlin 里解开（AAD / nonce / key 全对上）
  - 指纹：身份指纹、会话指纹两端一致
  - 篡改 1 bit 密文必须被拒（AEAD tag 生效）

## 已实现

| 模块 | 对应桌面端 |
|---|---|
| `Crypto.java` | `core/crypto.py` |
| `Protocol.java` | `core/protocol.py` |
| `Identity.java` | `core/identity.py` |
| `Session.java` | `core/session.py` |
| `UdpDiscovery.java` | `core/udp_discovery.py` + Android 的 MulticastLock |
| `Engine.java` | `core/peer_manager.py` 的编排职责 |
| `VeChatService.java` | 桌面端没有，Android 必须的前台服务保活 |

单文件 256 KiB 上限、64 KiB 文件块、seq 连续校验、sha256 校验、重名 `(1)(2)` 去重、`.part` → rename 原子落盘，都按桌面端逻辑实现。

## 0.6.0 改了什么（自动发现开关 + 通讯录）

1. **「自动发现」勾选框**：默认开启，关掉后 `UdpDiscovery` 的发送线程空转、不再每 3 秒往外广播；接收线程照旧，别人的播报还能收进来。状态存 SharedPreferences，重启保持；上线时通过 `VeChatService.EXTRA_AUTO_DISCOVERY` 带进 `Engine.start(ctx, nick, auto)`。
2. **设备列表变成「设备与好友（N）」并支持收起**：右上「收起/展开」按钮把整块列表折起来，聊天区变大；折叠状态也记在 SharedPreferences。
3. **通讯录（好友/信任列表）**：新增 `TrustedStore`，用 SharedPreferences 存 JSON 数组 `{node_id, nickname, ip, port, last_ts}`。**任何一次握手成功自动入库**（电脑拨进来也算），同一 node_id 只留一条。列表里会同时显示"当前在线的实时会话"和"通讯录里但暂不在线的"，后者点一下就直连上次的 IP:端口。
4. **长按删除**：通讯录条目长按弹确认框，删的是本地记录，不影响当前会话。

## 0.5.0 改了什么（发消息时好时坏）

文件发得顺、消息时好时坏，差别只有一个：文件是后台线程发的，文字是在主线程发的。

1. **聊天发送挪到后台线程**（线程名 `vechat-chat-send`）。Android 不允许主线程直接读写 socket，触发的 `NetworkOnMainThreadException` 会被原来的 `catch (Exception)` 吞掉、只返回 false，界面什么都看不出来。文件走的是 worker 线程，所以一直没事。
2. **失败不再静默**：`Session` 现在记录最近一次发送失败的原因（异常类名 + message），聊天窗口会打一行 `✗ 发送失败：<原因>`，同时 toast 出来。
3. **没发出去的字退回输入框**，不用重打。
4. 登录/收发逻辑没动，协议、指纹、握手全部不变，桌面端不用改。

## 0.4.0 改了什么（"发现了但点不动"）

真机实测发现两点：列表行是 ListView 的裸文字，看着像状态不像按钮；而且手机（10.22.62.x）和电脑（10.22.61.x）不在同一个 /24，`255.255.255.255` 不跨路由器、定向广播只覆盖本 /24，所以谁的广播都到不了对方——这解释了"收广播 18 包却一台都没列出来"（那 18 包多半是本机回环收到的自己那份）。

1. **列表行改成真正的按钮**：两行文字，第二行直接写"未连接 · 点我连接"或"已连接 · 点我发消息"，一眼能看出可点。
2. **「扫描」= 广播 + 主动扫网段**：广播照发，同时对本地 Wi-Fi 网卡所在 /24 及前后各一个 /24 做 TCP 端口探测（5000/5001/5002，96 线程，300ms 超时，约 5–9 秒），扫到开放端口后逐个握手，握手成功的那台就是 VeChat 对端。这条路走的是单向 TCP，不受广播是否能跨子网影响。
3. **记住上次那台**：任何一次握手成功（含电脑主动拨入）都会把对方 IP/端口/昵称存进 SharedPreferences。下次打开哪怕一台都没发现，列表里也有"上次的 111 10.22.61.219:5000 点我重连"按钮，不用手打 IP。
4. **诊断行加了"他人包数"**：显示 `收广播 N 包（他人 M）`，M 恒为 0 就说明广播确实没跨过来，只能靠扫描或直连，这是判断问题性质的直接证据。

## 0.3.0 改了什么（针对"文件难找 + 发送没反应"）

1. **收到文件落在系统「下载/VeChat/」**，不再只躺在 `/data/data/com.vechat.app/` 里。API 29+ 走 MediaStore（不需要存储权限），API 26–28 直接写公共下载目录（会申请一次存储权限）。手机自带的"文件"App 直接能看到，不用 root 也不用复制。
2. **连接自动选中**：之前对方主动拨进来时，用户没点过列表，`selectedNodeId` 是空的，"发送/文件"一直是灰的，按下去当然没反应。现在会话一就绪就自动选中，按钮立即可用。
3. **发送失败不再静默**：消息为空、没会话、会话已断，都会弹 toast 说明原因。
4. 依赖 Android 系统分区存储，不引入 AndroidX（还是只有 BouncyCastle 一个第三方库）。

## 0.2.0 改了什么（针对"能看到电脑但连不上"）

1. **状态栏不再吞错误**：之前 `refreshToggle` 会把 `onNotice` 的报错覆盖成"在线 · TCP 5000"，拨号失败看起来像没反应。现在所有提示都写进聊天日志。
2. **加手动连接**：IP + 端口 + 连接按钮，完全绕过 UDP 广播。AP 隔离的校园网/公司网下这是唯一可靠的路。
3. **诊断行**：显示 `节点 xxxxxxxx · UDP 5100 · 收广播 N 包`。
   - `收广播 0 包` → 手机一个包都没收到，就是路由器把广播掐了（AP 隔离 / 客户端隔离），走手动连接。
   - `收广播 >0 包` 但列表空 → 解析/过滤问题，把这一行数字发我。
4. **掉线不再删行**：对端 10 秒没广播只标"已离线"，列表不再闪烁、点击也不会点到错行。
5. **身份文件加固**：改用原子替换 + 回读校验。之前 delete+rename 在某些 ROM 上写坏 `identity.json`，下次启动会重建身份 → node_id 变了 → 电脑列表里出现好几个同名"新账号"。

## 装与联调

1. 手机允许"安装未知来源"，装 `VeChat-android-0.6.0-debug.apk`（debug 签名，仅自用）。
2. 打开 App → 填昵称 → 点"上线"（首次会弹通知权限，必须给，否则前台服务降级、后台容易被杀）。
3. Windows 端启动 VeChat，两边**同一个 WiFi**。
4. 各自列表里出现对方（最多 3 秒一轮广播）→ 点一下 → 日志出现 `✓ 完成握手` → 发消息 / 发文件。
5. 如果手机列表一直空：把电脑的 IPv4 填进手机的"手动连接"框（端口 5000）→ 点连接，能连通说明只是广播被拦。

## 已知限制（云端无法验证的部分）

- **UI 没在真机上跑过**：布局是代码搭的，密度、状态栏留白、输入法顶起这些只能装了才知道。
- **广播发现未做真机联调**：`255.255.255.255` 在部分路由器（AP 隔离 / 客户端隔离）不通，代码已补定向广播兜底，但仍需实测。
- **接收文件在应用私有目录**：`/data/data/com.vechat.app/files/received_files/`，没有导出到相机的"下载"目录，后续接 MediaStore。
- **锁屏保活**：已用前台服务 + MulticastLock，国产 ROM 仍需在设置里手动关闭电池优化。
- **大文件**：SAF 选的文件先整份复制到 cache 再发，2 GB 文件会有短暂双份占用；后续改成流式发送。

## 下一步待办

1. 真机装上跑一遍，把 UI 截图和实际日志发回来，据此调布局。
2. 用真机 + Windows 端做一次完整互通（握手 / 中文消息 / 100 MB 文件 / 断线重连）。
3. 需要发版才做：生成 keystore、`assembleRelease`、加图标与签名配置。

## 构建命令（云端复现）

```bash
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
export ANDROID_HOME=/home/user/android-sdk
cd VeChatAndroid
./gradlew :app:testDebugUnitTest    # 跨语言一致性
./gradlew :app:assembleDebug        # 出包
```
