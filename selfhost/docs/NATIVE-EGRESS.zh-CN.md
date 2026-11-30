# 自建桌面与手机构建会连接哪里

启用自建构建后，桌面和手机的服务发现从部署者指定的 HTTPS 地址开始。个人邮箱登录、群聊、执行器和设备中转各自需要有服务端。更换客户端地址不会自动部署这些服务。默认的上游构建继续使用上游的服务发现和更新策略。[上游版本 v0.1.150](https://github.com/makecindy/cindy/releases/tag/v0.1.150)

此页记录原生客户端的代码和离线测试。Web 页面、无图形界面的 Host、模型客户端程序、用户安装的插件、操作系统服务和推送供应商各自拥有独立的网络能力。

## 连接清单

证据分为“离线实测”“源码核查”和“待验”。离线实测执行真实 TypeScript 或构建配置，用替身记录将要发出的请求。所有路径从仓库根开始。

| 功能和触发时机 | 上游连接或数据 | 自建构建的行为 | 证据 |
|---|---|---|---|
| 启动、对区切换、镜像与离线缓存 | 主配置、镜像、磁盘缓存、打包配置可以提供后续服务地址 | 主站和可选镜像固定为配置中的 HTTPS 地址。服务器响应、缓存和包内配置须通过相同的来源、端口、协议及地区检查。仅聊天服务可显式共用另一来源 | 离线实测。两种客户端加载、断线回读、错误地区、官方缓存与错误镜像均有用例。[启动测试](../tests/native_profile.mjs) |
| 登录、群聊、文件、伙伴、语音和分享 | 区域配置提供认证、聊天、设备、对象存储、模型接入、语音、分享和第三方连接器地址 | 这些服务地址经过清单验证。实际接口、WebSocket 和服务端返回的文件链接仍须逐项验收。没有后端的可选功能应在自建服务配置中清空；必填字段必须有自有服务 | 清单读取离线实测。功能覆盖见[全功能清单](PARITY.zh-CN.md)和[上游公开配置](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.json) |
| 登录后的桌面在线心跳 | 每 60 秒向配置的服务发送用户标识、版本、平台 | 留空会跳过。启用时使用自有端点并拒绝 HTTP 重定向。开发者可以独立启用自己的在线状态服务 | 发送适配器离线实测。定时器及真实心跳后端未在本轮联调。[桌面适配器](../../apps/desktop/src/main/heartbeatService.ts) |
| 桌面更新和运行组件 | 发布版读取 release/beta 清单，并从 CDN 下载更新或打包组件 | 旧环境变量不能覆盖自建源。无更新源时跳过网络。自建模式的版本清单禁用重定向与会话 Cookie，桌面更新包和运行组件下载拒绝重定向，保留原有大小与 SHA-256 校验 | release/beta 请求参数与空源离线实测。安装、签名与回滚仍需整包验收。[版本检查](../../apps/desktop/src/main/manifestService.ts) · [更新下载](../../apps/desktop/src/main/updateService.ts) · [运行组件](../../apps/desktop/src/main/agent-binaries/factory.ts) |
| Linux 上没有 Codex 或 Claude Code | 上游尝试兼容的本机命令和旧缓存，最后可从 CLI 发布者下载已固定的版本 | 先尝试本机工具和缓存。仍然缺少时，返回请管理员安装工具的原因。Windows 自有更新组件和用量由另一路径处理 | 两种缺失情形均已离线实测。替代 Linux 系统命令探针，未启动模型进程。[Linux 准备程序](../../apps/desktop/src/main/agent-binaries/linux-runtime-fallback.ts) |
| Android/iOS 前台启动时更新 | 上游可以绑定 Expo EAS 项目或由旧更新桥覆写地址 | 两地区分别查自有 HTTPS 区域路径下的 `/updates/manifest`。保留原生自动更新、回滚保护以及已配置的代码签名证书。忽略旧 EAS 项目、旧通道头和运行时 URL 覆写 | 真实 Expo 配置在两地区和两种旧环境组合均已离线实测。发布者须实现 Expo 更新协议并托管所有资源。原生库执行的请求、服务端提供的资源及重定向仍待抓包；未签发安装包。[移动构建](../../apps/mobile/app.config.js) |
| 使用统计及身份绑定 | 桌面加载 TapDB，手机可在用户同意后启动原生统计组件 | 桌面解析到不导入 SDK 的模块。手机跳过 SDK 初始化及身份绑定。设置页说明当前状态 | 真实 Vite 构建配置、移动入口及身份变更离线实测。原生第三方库仍需安装包检查。[桌面构建](../../apps/desktop/vite.renderer.config.ts) · [手机统计](../../apps/mobile/src/analytics/mobileTapdb.ts) |
| 崩溃转储、远程诊断 | 桌面 Crashpad 原有配置只写本地。另有日志上传渠道；手机支持主动上传日志 | 保留本地转储和本地诊断。自建版无远程上传目标，即使构建环境残留原日志接收端也不会启动这条上传链路 | 桌面与手机有效旧目标离线实测。Crashpad 为源码核查。[上游本地转储开关](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/startup-diagnostics.ts#L595) · [手机诊断](../../apps/mobile/src/debug/mobileDiagnosticUpload.ts) |
| 系统推送、设备 token、远程通知 | iOS APNs、Android FCM 与令牌注册可以独立于群聊运行 | 自建版关闭系统推送、旧同意状态、诊断取 token 和 Agent-Net 通知登记。构建清除 Google 配置文件、设置 Firebase 自动初始化与统计开关。没有自建系统推送供应商 | JS 入口、Expo 配置和 Android 插件参数离线实测。真机令牌、iOS 原生进程与 Firebase 合并清单待验。手机保持在线时仍可通过自建聊天连接收消息。[推送实现](../../apps/mobile/src/notifications/pushNotifications.ts) · [Android 插件](../../apps/mobile/plugins/with-native-profile-notification-policy.js) |
| Android 用户开启常驻聊天 | 原生前台服务持有当前连接配置和访问令牌，通过 WebSocket 收取通知 | 继续使用前台明确开启的聊天服务。上游源码显示配置仅在内存中，无开机接收器，禁止跟随重定向。与操作系统远程推送是两条路径 | 原生实现源码核查。后台收信、系统省电杀进程与恢复均待 Android 真机确认。[上游 Android 服务](https://github.com/makecindy/cindy/blob/v0.1.150/apps/mobile/modules/cindy-chat-notifications/android/src/main/java/app/cindy/notifications/ChatConnectionService.kt) |
| 同账号配对与跨账号分享 | 原生应用可另开官方跨账号连接；当该连接停用时，旧路由可回落到主连接 | 同账号设备仍走地区配置允许的连接。跨账号的任务分享、供应商分享在此版停用。为这些范围指定主连接或强制重连也不能建立对外连接 | 原共享路由测试共 25 项。新用例记录套接字次数并检验同账号路径。旧的同账号协议测试与跨账号功能分别记账。[路由及测试](../../packages/device-link/src/__tests__/routedClient.test.ts) |
| 远程桌面和文件点对点传输 | 上游视频或文件传输失败时可使用 Cloudflare、Google 的 STUN 服务发现公网地址；系统也可下发 TURN 转发地址 | 本轮涉及的桌面主进程、捕获/查看端、移动查看端和文件传输入口在自建模式使用空的外部 ICE 服务器列表。有直连地址时仍可尝试。跨 NAT 打洞或 TURN 保障尚待接入自有基础设施 | 桌面获取配置与手机网页查看器离线实测，其他调用点源码核查，无真机音视频联调。[上游默认主机](https://github.com/makecindy/cindy/blob/v0.1.150/packages/device-link/src/remoteDesktopIce.ts#L22) · [桌面适配器](../../apps/desktop/src/main/remote-desktop/iceConfig.ts) |
| 电脑控制驱动安装 | 桌面内置脚本可连接 Cindy hotfix，并回落到驱动发布者 | 桌面自建构建关闭在线安装与版本源，不显示可复制的官方安装命令。管理员可以预装兼容的驱动，Host 的独立运行方式沿用其自身策略 | 自建桌面运行时安装入口离线实测；本轮未执行输入控制。[桌面适配器](../../apps/desktop/src/main/mcp-integrations/computer.desktop.ts) · [共享实现](../../apps/desktop/src/main/mcp-integrations/computer.ts) |
| 用户协议和隐私链接 | 上游使用区域网站，由系统浏览器在用户点击后打开 | 自建构建打开运营者自己的 `/{region}/terms`、`/{region}/privacy`。桌面礼品卡条款也指向同一来源。运营者负责提供页面 | 两地区桌面与手机隐私/协议地址离线实测。[手机链接](../../apps/mobile/src/config/legalLinks.ts) · [桌面链接](../../apps/desktop/src/shared/legalLinks.ts) |
| 用户授权的模型、GitHub、外部工具和插件 | 提供的模型地址、GitHub API、自选渠道、外部网页或联网插件可以直接连接第三方。上游代码中的归因请求头可含 `https://cindy.app` | 模型、工具与权限必须逐项配置。归因请求头随请求发送给选中的服务商，头值本身不会向 Cindy 网站发起请求。工作区外挂的浏览器、子进程和插件可以独立联网 | 源码核查。逐个启动自有 harness、所有工具、市场内容及第三方登录仍待验。[归因请求头](../../apps/desktop/src/main/maker-host/provider-app-attribution.ts) · [本地模型下载入口](../../apps/desktop/src/main/local-model-runtime/llamaCppDownloads.ts) |

## 如何复查

在含官方标签及本补丁的仓库根运行。需要 Git、Python 3、Node.js 和该项目锁定的开发依赖。Node 能从项目解析 `esbuild` 即可。也可以将 `ESBUILD_MODULE` 设为已安装模块的绝对路径。

```sh
python selfhost/egress/inventory.py . --check selfhost/egress/native-hosts.tsv
node --test selfhost/tests/native_profile.mjs selfhost/tests/native_egress.mjs
pnpm --filter @cindy/device-link test src/__tests__/routedClient.test.ts
```

在 Windows 的隔离源码副本中，新出站测试 **11/11**，启动配置与加载器测试 **9/9**，真实 Device-Link 路由模块测试 **25/25**。Node 测试没有安装 Electron、Android 或 iOS 客户端。设备、通知、操作系统代理、原生库和更新传输均使用有明确边界的替身。

固定源码提交为 `49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815`。扫描 8,381 个原生相关源码或构建文件，得到 664 条 HTTP(S)/WS(S) 字面主机记录，涉及 177 个不同的主机写法。105 条位于整行注释，另有 559 条来自代码或行尾注释。表格记录路径、行号、协议与主机；构建地址、示例、文档和 XML 命名空间也可能出现。拼接地址、STUN/TURN、SDK 内部、自启动子进程、DNS 以及操作系统证书检查需要另行确认。[可复算明细](../egress/native-hosts.tsv) · [扫描条件和实现](../egress/inventory.py)

## 发行版验收

1. 使用独立应用身份、测试账号和空应用数据，在自己的 HTTPS 服务上发布配置、协议页面及测试更新。分别保留正常更新、无更新、清单签名错误和无法连接四种场景；无更新响应必须符合所用更新协议。
2. 在隔离网络记录测试应用及其子进程的域名、目标 IP、端口与时间。除测试自有地址外默认拒绝出站，记录系统服务和子进程的来源。复查清单、启动、登录、静置、群聊、异常退出、更新、跨账号分享和重连等触发时刻。无须解开 TLS 或安装第三方根证书。
3. 对带旧缓存的测试副本作同样检查。分别验证桌面和 Android 同群双向收发、锁屏恢复与消息顺序。由部署者决定是否启用自有 STUN/TURN、推送或其他连接器；每个新增服务都应提供单独的端点、验收和权限说明。

## 从开发依赖安装开始检查

2026-11-30 初次为 Android 准备依赖时，原仓的根安装钩子也下载桌面运行工具。上游 ripgrep 下载失败后，它请求了 `hotfix.cindy.app` 的 Windows ripgrep 压缩包并收到 404。这是构建机上的工具下载，与群消息流量分开记录。自建分支现已从通用安装钩子移除桌面工具下载。显式执行桌面工具准备或 Android 平台工具准备时，主来源仍可为工具作者；备用地址须由管理员配置，禁止 Cindy 官方域名，备用请求拒绝 HTTP 跳转。

在隔离 Windows 目录，启用拒绝官方域名的 Node 网络检查后，以此前准备的依赖缓存执行移动端冻结锁文件离线安装。pnpm 11.28.9 成功结束，3 个 Node 进程加载守卫，0 次官方域名请求被拦截。包括两类工具下载和地址判断共 27 项测试通过。这里没有操作系统级所有子进程抓包。[构建镜像边界回归](../tests/build_mirror.mjs)
