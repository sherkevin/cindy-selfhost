# Cindy Selfhost

本社区项目基于 Cindy v0.1.150 的公开源码。你可以在自己的电脑上登记账号、通过自有邮件服务登录、创建文字群，并把点名任务保存到磁盘。原版移动聊天模块与登录组件已经接通自建服务。原版 Web 群聊已通过双浏览器验收。Windows、Android 及其他界面的验收进展记录在[功能矩阵](docs/PARITY.zh-CN.md)。

要先试用 Aindy 的多伙伴协作，请按[浏览器预览快速启动](docs/PREVIEW-QUICKSTART.zh-CN.md)选择真实模式。登录后可建群、选择伙伴，并在消息时间线查看执行结果。需要离线安装、原地升级或回退时，按[自托管预览离线包](docs/PREVIEW-PACKAGE.zh-CN.md)操作。

## 运行自建群聊

需要 Python 3.11 或更新版本。以下命令在仓库根目录执行，可在 Linux、macOS 上运行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r selfhost/chat/requirements.txt
python -m unittest discover -s selfhost/chat -v
python selfhost/chat/server.py --db "$HOME/.local/share/cindy-selfhost/chat.sqlite" init-user "Project owner"
python selfhost/chat/server.py --db "$HOME/.local/share/cindy-selfhost/chat.sqlite" serve --port 3018
```

Windows PowerShell 使用 `py -3 -m venv .venv`，再用 `.\.venv\Scripts\python.exe` 运行上述 Python 命令，数据路径可设为 `"$env:LOCALAPPDATA/CindySelfhost/chat.sqlite"`。每次运行 `init-user` 都创建一个独立账号，请保存首次输出的本地测试令牌。服务监听 `127.0.0.1`，SQLite 保存用户、伙伴、群、消息、读位和执行记录。要使用邮箱验证码登录，管理员可用 `bind-email` 给已有账号绑定邮箱，或用 `init-email` 新建账号。[邮箱与邮件服务器配置](chat/AUTH.md)

需要让只能出站的 Windows、VIP 或原生客户端接入同一个服务时，可按[单 IP HTTPS 入口](deploy/README.zh-CN.md)生成 Caddy 配置和原生服务清单。

## 可以复核的行为

| 功能 | 已验证范围 |
| --- | --- |
| 原有开源代码 | 客户端、Android/iOS 工程、桌面、Host、Headless 和两种中转在仓库原路径保留。单独发布的协议源码在 `selfhost/upstream/cindy-protocol`。两个项目的许可与告知文件都保留。 |
| 自建文本群聊 | 创建账号、登记自有伙伴、建群、添加或移除成员、文字点名、主群与话题消息、已读与历史分页。其他账号可使用自建分享站的邀请链接进群，实测覆盖权限开关和撤销。[邀请站配置与测试](chat/INVITATIONS.zh-CN.md) |
| 实时同步 | 发布标签中的真实移动端聊天模块通过 HTTPS 调用自建服务，第二个客户端用真实的 WSS 订阅收到新消息。断线补取、重复提交和成员权限另有回归测试。 |
| 原版 Web 群聊界面 | 两个浏览器分别登录，使用原有群聊输入框收发消息。第二个浏览器恢复网络后自动补回消息，退出只影响这个浏览器。[原版界面截图与验收](docs/WEB-GROUPS.zh-CN.md) |
| 个人邮箱登录 | 预登记用户用官方登录组件接收验证码，登录后访问群聊，刷新会话并退出。测试实际收取了回环 SMTP 邮件。[登录记录](tests/UPSTREAM-AUTH.zh-CN.md) |
| 同账号设备互通 | 上游自建中转允许主人批准两个控制端，用各自设备签名互通。移动端恢复逻辑在断线后找回消息。[设备互通记录](tests/DEVICE-LINK.zh-CN.md) |
| 跨电脑中转 | Windows 的审核员与 Linux 上的项目负责人使用原版 AgentNet 通过自建中转交换合成请求和回执。[两端日志及复跑方法](tests/CROSS-HOST-RELAY.zh-CN.md) |
| 群外管理 | HTTP、本地 MCP 或带登录授权的远程 MCP 都可在群外建群、读消息、派单及审核。Chrome 已通过自建 Keycloak 登录并同意授权，标准 MCP 客户端在隔离环境完成操作。[远程 MCP 证据与配置](supervisor-mcp/REMOTE.zh-CN.md) |
| Windows 原生窗口 | 在原生界面邮箱登录、发群消息、接收测试回复、退出。群消息自动显示，退出后不再显示群。[窗口截图与时间线](docs/DESKTOP-PRIVATE-CA.zh-CN.md) |
| 原生客户端启动配置 | 构建桌面或手机包时可指定自有 HTTPS 服务。测试覆盖主入口、备用、缓存及包内清单。完整安装包流量需要另验。[自建构建配置](docs/NATIVE-PROFILE.zh-CN.md) |
| 同一伙伴的分群会话 | 两个独立合成群共用角色设置。真实 Claude Code 使用自配模型，原生 Codex 使用本地模拟模型，退出进程再进入仍能各自续聊。[分群实测](tests/harness/README.zh-CN.md) |
| 群内自动返工 | Linux 上的 Codex 负责人和 Claude Code 工程师与 Windows 上的 Claude Code 审核员共用一个群。三个角色均使用自配模型。群外主管断开后，他们两次完成派单、交付、返工与验收，分别用时 33.1 秒与 42.7 秒。[跨机运行回执](tests/harness/HYBRID-TEAM.zh-CN.md) |
| 群聊附件 | 原版移动端上传模块把附件发到自建 SeaweedFS。另一成员可读回原件，退出群后原下载链接失效。已实测覆盖、分段下载和过期附件清理。[附件配置与实测](chat/MEDIA.zh-CN.md) |
| 图片理解（P0） | 合成 PNG 经操作员配置的回环视觉模型识别出固定两行文字；原版 Host 附件发送、真实 runner、视觉/文本模型和最终群消息已有受控端到端证据，媒体 grant 的房间/成员/跨群/过期反例有回归。真实 aiohttp/SeaweedFS/Chromium 入口仍需独立验收。[配置与证据](chat/MEDIA.zh-CN.md#2026-12-06-图片理解p0) |
| 实际文件交付 | 在 VIP Linux 用 Codex 招入产品经理、UI 设计师、工程师、独立审核员，分别读写授权文件。两轮交接板验收均产生真实网页、样式、需求及审核文档，群外账号可导出。[复跑和交付物](docs/PROJECT-FILES.zh-CN.md) |
| 执行任务 | 明确点名会入队。领取、续租、结算和下一位伙伴的交接在同一台测试服务器上做过协议测试。两个群能并行，同一伙伴在同一群和话题里的工作按消息顺序领取。超时后可重新领取，过期执行者提交的结果会被拒绝。 |
| 群内临时招募 | 开始时只有一名 Codex Leader。它选出两个角色，由独立运行的主机启动真实 Claude Code 工程师与审核员。服务记录两者同时工作，最后由群外主管验收。[模板配置与原始回执](docs/DYNAMIC-RECRUITMENT.zh-CN.md) |
| 多阶段工程 | 管理员可以设阶段和总预算。一个真实 Codex 与四个 Claude Code 自主完成 20 次任务、38 次文件操作。群外主管启动后不再派单，群服务中途重启后继续工作，四段均有独立审核回执。[实际用时与恢复](docs/MILESTONES.zh-CN.md) |
| 模型与设备 | 两台机器的真实模型验收使用合成文本任务。Android 原生界面、长时间真实模型工作及完整安装包的联网行为待验。 |

普通群消息按房间保存，话题另有根消息编号。默认任务处理文字。管理员可给一个群授权少数指定文件，再按角色分配读、写和审核权。任务分配使用 90 秒租约。一次原始点名最多生成 64 个任务，后续自动交接最多 12 层。在无额外外部副作用的这个文本范围内，结算和回帖在同一事务中提交。

## 继续补齐

1. 用桌面与手机的完整界面验收自建登录、刷新与退出，再补齐更多登录方式。
2. 把已有 Device Link 和 Agent Net 中转接到自建身份和设备目录，验证只允许出站连接的执行机能够工作。
3. 验证负责人离线后连续两小时的工作、服务重启、跨机招募与备用主机接管，以及不同群的伙伴在图形界面中的会话隔离。
4. 逐项验收真机附件预览、Web 操作界面、推送、更新与离线重连，再用仅允许访问自有服务的环境验证完整安装包。其它企业、语音、模型目录、插件与第三方渠道功能见差距清单。

完整开源验收需包含至少一条完全由开源组件构成的执行路径。Claude Code 由使用者按其许可单独安装。本仓库不提供它的专有程序。

[群服务接口与测试](chat/README.md) · [上游移动端复测](tests/UPSTREAM-MOBILE.zh-CN.md) · [逆向与兼容验证工具](docs/TOOLS.zh-CN.md) · [开源范围与差距清单](docs/UPSTREAM.zh-CN.md) · [上游源码版本](UPSTREAM.json)
