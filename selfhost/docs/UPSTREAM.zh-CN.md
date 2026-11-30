# Cindy 上游开源范围与自托管验收

截至 2026-11-30，上游最新正式发行是 **v0.1.150**，发布于北京时间 11 月 30 日 11:30。用于对照既有安装的版本是 **v0.1.148**。客户端、两类中转和本地执行器已有可复用源码；身份服务、正式群聊的权威服务以及部分配套云服务仍需独立提供。[最新发行](https://github.com/makecindy/cindy/releases/tag/v0.1.150) · [上一版](https://github.com/makecindy/cindy/releases/tag/v0.1.148) · [官方仓库范围](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L135-L153)

| 用途 | 本次核对的源码修订 | 使用方式 |
| --- | --- | --- |
| 最新正式客户端 | [49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815](https://github.com/makecindy/cindy/tree/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815) | 固定构建和包依赖，后续更新单独跑兼容测试。 |
| 既有客户端 | [a5029cae95a0b1bf9578c554df5035fa8e95d6fc](https://github.com/makecindy/cindy/tree/a5029cae95a0b1bf9578c554df5035fa8e95d6fc) | 对涉及现有客户端的请求和响应分别保留测试样例。 |
| 单独发布的共享协议库 | [aa1d60b574e3187ab862d65bf1e811f5a6c4f0c1](https://github.com/makecindy/cindy-protocol/tree/aa1d60b574e3187ab862d65bf1e811f5a6c4f0c1) | 仓内说明列出适用业务域。该修订是单独核对的协议版本，并不意味着两个客户端发行都依赖这一提交。群聊接口另从各版 Chat Server 客户端取证。 |

## 服务清单

下表区分上游能取得的组件与完整自托管仍需验收的行为。某个服务具有公开配置项，只能证明客户端会访问它。表中列出的验收项是尚待逐项验证的目标。

| 能力 | 上游已证实 | 自托管还需交付或验收 |
| --- | --- | --- |
| Windows、Linux、Android、Web | Electron 桌面端与 Expo/React Native 手机端有源码，另有 Host 的浏览器适配层与打包入口。[客户端](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L139-L148) · [浏览器适配](https://github.com/makecindy/cindy/blob/v0.1.150/apps/host/src/web-client-build.mjs) | 配置独立服务地址、打包并签名。分别验证桌面、Android 原生端和浏览器能登录同一自建系统，双向发消息、查看同群与执行操作；浏览器适配层的存在不能证明全功能等同于桌面。 |
| 账号和设备身份 | 已有登录客户端、手机版令牌恢复及回调端点。上游提供的跳过登录模式仅能使用本机功能。[鉴权客户端](https://github.com/makecindy/cindy/tree/v0.1.150/packages/auth-client) · [登录模式](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L148-L153) | 对接可自托管的身份服务，实现客户端实际需要的登录回调、令牌刷新和撤销、用户与设备归属。验证另一账号不能冒用设备、伙伴、私聊或群权限。 |
| 群聊、伙伴、会话和任务 | 公开的桌面适配器和群产品规则涵盖建群、成员、消息、群话题、执行及授权。同一伙伴按群和话题区分执行会话。完整 Chat Server 不随主仓发布。[正式群规则](https://github.com/makecindy/cindy/blob/v0.1.150/docs/product-rules/bot-group-chat.md) · [适配器源码](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServer.ts) | 补齐各版本真正消费的 HTTP 与实时事件，持久化成员、消息、执行状态、已读位置与附件权限。验证并发点名、重试去重、乱序、断线补取、授权撤销、工作租约和过期执行结果的拒收。 |
| 跨机器连接 | Device-Link 已公开可独立运行的中转内核、设备配对和媒体中转；Agent-Net 也有中转和 CLI。共享协议库只声明特定协议包。[Device-Link](https://github.com/makecindy/cindy/blob/v0.1.150/packages/device-link-relay/package.json) · [Agent-Net](https://github.com/makecindy/cindy/tree/v0.1.150/packages/agent-net-relay) · [协议清单](https://github.com/makecindy/cindy-protocol/blob/aa1d60b574e3187ab862d65bf1e811f5a6c4f0c1/README.md#L21-L35) | 优先部署已有中转，接入自有认证和公网 TLS。验证只能向外联网的两个执行机可以注册、断网重连、撤销配对，并互通受权任务。 |
| 执行器、模型与群外管理 | Headless 暴露 Codex、Claude Code、Pi 适配器，仓库也提供本地工具与编排代码。引擎和模型具有各自的授权条件。[Headless](https://github.com/makecindy/cindy/blob/v0.1.150/apps/cindy-headless/README.md) · [工具实现](https://github.com/makecindy/cindy/tree/v0.1.150/packages/lizi-mcps) | 使用运营者自己的模型地址。实现并验证群外负责人通过受权接口创建群、查看历史、派工和审核，退出后群内任务持续。隔离执行、重试和审计应覆盖本机及远程执行。 |
| 文件、附件、OAuth 与外部渠道 | 端点清单列出对象存储、OAuth 中转、Webhook、Telegram/飞书/Slack 等。仓库另有部分公开渠道协议。[全球端点](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.global.json) · [公开渠道协议](https://github.com/makecindy/cindy-protocol/tree/aa1d60b574e3187ab862d65bf1e811f5a6c4f0c1/packages) | 选择自托管对象存储并补兼容层，验证上传、下载、签名过期和成员撤销。启用哪个第三方集成，就用该运营者注册的客户端和回调完成验收；未接入的集成公开标出。 |
| 分发、目录、推送与其他云功能 | 两份区域配置列出更新、模型目录、技能与插件、分享、心跳等。客户端还包含独立于统计开关的心跳。上游可构建云主机镜像。[国际配置](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.global.json) · [大陆配置](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.json) · [心跳规则](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L231-L266) · [镜像配方](https://github.com/makecindy/cindy-cloud-images/tree/761c57aa16f775888420c6d59e5fbbdcc5a4f80b) | 更新与签名、插件/模型目录、分享、语音、手机系统推送、托管主机控制面逐项登记。前台 WebSocket 同步与手机锁屏推送单独验收。完整复刻还需补完宣称支持的供应与管理服务。 |

## 源码与发行边界

1. 上游源码原则上使用 Apache-2.0。再分发附带许可证，保留适用的版权声明与 NOTICE，修改上游文件时标明变更。合理说明代码来源与对外使用上游名称、商标和图标涉及不同权限。项目发布自己的名称与签名，保留上游归属。[Apache-2.0 第 4、6 条](https://github.com/makecindy/cindy/blob/v0.1.150/LICENSE) · [上游 NOTICE](https://github.com/makecindy/cindy/blob/v0.1.150/NOTICE)
2. 发行前按实际产物核对上游 SBOM 和受限组件清单。Claude Code CLI、Claude Agent SDK 及其各平台包被上游列为专有；Windows 更新器所用的 VC++ Runtime 和 SenseVoice 语音模型有单独条款。保留用户自行配置 Claude Code 的适配入口，同时另验只使用开放许可执行器的工作流程。分发整套二进制需要独立审查。[受限组件清单](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/resources/THIRD-PARTY-RESTRICTED.txt) · [第三方声明与 SBOM](https://github.com/makecindy/cindy/tree/v0.1.150/docs/legal/notices)
3. 模型权重、数据集、提示词、商标及有独立标识的资产按各自说明处理。云镜像仓明确将商标、壁纸及指定素材排除在其代码授权之外。公开协议仓同样提供自己的许可证和归属声明。[主仓许可说明](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L268-L277) · [镜像资产说明](https://github.com/makecindy/cindy-cloud-images/blob/761c57aa16f775888420c6d59e5fbbdcc5a4f80b/README.md#L143-L147) · [协议仓许可](https://github.com/makecindy/cindy-protocol/blob/aa1d60b574e3187ab862d65bf1e811f5a6c4f0c1/README.md#L52-L60)

## 交付顺序

1. **锁定公开源码。** 记录提交、Git LFS 对象、依赖锁及运行环境。上游 v0.1.150 需要 Node.js ≥22.13、pnpm ≥11.25 且 <12、Git LFS。分别核对源文件和 LFS 素材是否实际取得。上游的 remote 开发入口指向官方服务器，自建验收要使用单独配置。[安装指南](https://github.com/makecindy/cindy/blob/v0.1.150/README.zh-CN.md#L155-L196)
2. **接通最短真实路径。** 在测试账号和隔离数据中完成登录、建群、邀请、发消息、另一端实时收到、断线补取、重启后恢复。从真实客户端发出的请求核对响应和显示。模拟协议测试与安装版互通分别计数。
3. **接通跨机协作。** 给同一伙伴在两个群中分派不同测试任务，核对群级会话编号和工具范围。让一位 Codex 负责人并行派给两位执行伙伴，覆盖问答、返工、验收、工作节点掉线恢复，以及群外管理者离开两小时后读取完整结果。
4. **验证自托管边界与发布。** 使用允许的自有服务和明确选择的模型供应地址，在测试网络记录启动、登录、同步、升级检查各流程的对外连接。为各端发布源码对应的构建、清单、可复现的验收命令，并登记尚缺功能。只有通过相应路径实测的功能才可以列为已兼容。
