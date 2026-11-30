# Cindy Selfhost

这是一个社区维护的自托管项目。仓库以 Cindy 官方发行版 v0.1.150 的完整源码为基础。当前首版可以在一台电脑上运行独立的文本群聊服务，通过 HTTP 或 WebSocket 收发消息，并将点名任务持久保存。它适合开发和兼容性验证。原版手机客户端的协议模块已与该服务互通；直接用官方安装包登录自建服务仍有工作要做。

## 运行首版

需要 Python 3.11 或更新版本。以下命令在仓库根目录执行，可在 Linux、macOS 上运行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r selfhost/chat/requirements.txt
python -m unittest discover -s selfhost/chat -v
python selfhost/chat/server.py --db "$HOME/.local/share/cindy-selfhost/chat.sqlite" init-user "Project owner"
python selfhost/chat/server.py --db "$HOME/.local/share/cindy-selfhost/chat.sqlite" serve --port 3018
```

Windows PowerShell 使用 `py -3 -m venv .venv`，再用 `.\.venv\Scripts\python.exe` 运行上述 Python 命令，数据路径可设为 `"$env:LOCALAPPDATA/CindySelfhost/chat.sqlite"`。每次运行 `init-user` 都创建一个独立账号；保存首次输出的本地测试令牌。服务监听 `127.0.0.1`，SQLite 保存用户、伙伴、群、消息、读位和执行记录。群服务不能直接为官方客户端提供整套登录流程。

## 首版可复核的行为

| 功能 | 已验证范围 |
| --- | --- |
| 原有开源代码 | 客户端、Android/iOS 工程、桌面、Host、Headless 和两种中转在仓库原路径保留。单独发布的协议源码在 `selfhost/upstream/cindy-protocol`。两个项目的许可与告知文件都保留。 |
| 自建文本群聊 | 创建账号、登记自有伙伴、建群、添加或移除自有伙伴、文字点名、主群与话题消息、已读与历史分页。数据库重开后仍能读取历史。 |
| 实时同步 | 发布标签中的真实移动端聊天模块通过 HTTPS 调用自建服务，第二个客户端用真实的 WSS 订阅收到新消息。断线补取、重复提交和成员权限另有回归测试。 |
| 执行任务 | 明确点名会入队。领取、续租、结算和下一位伙伴的交接在同一台测试服务器上做过协议测试。两个群能并行，同一伙伴在同一群和话题里的工作按消息顺序领取。超时后可重新领取，过期执行者提交的结果会被拒绝。 |
| 模型与设备 | 队列测试使用合成工作者，只运行文本协议。尚未通过自建登录链路在 Windows、Linux 和 Android 原生界面用真实模型完成长任务验收。 |

普通群消息按房间保存，话题另有根消息编号。队列仅为聊天任务签发执行，不授予模型读取主机文件或调用系统工具的权限。任务分配使用 90 秒租约。一次原始点名最多生成 64 个任务，后续自动交接最多 12 层。在无额外外部副作用的这个文本范围内，结算和回帖在同一事务中提交。

## 继续补齐

1. 接通自建身份服务，贯通桌面和手机的首次登录、刷新、注销与设备绑定。
2. 把已有 Device Link 和 Agent Net 中转接到自建身份和设备目录，验证只允许出站连接的执行机能够工作。
3. 连接真实 Codex 和用户自配的可选 Claude Code。验证同一伙伴在不同群获得不同引擎线程，以及负责人退出后的两小时运行、故障恢复、返工与验收。
4. 逐项验收附件、Web 操作界面、推送、更新与离线重连，再用仅允许访问自有服务的环境验证完整安装包。其它企业、语音、模型目录、插件与第三方渠道功能见差距清单。

完整开源验收需包含至少一条完全由开源组件构成的执行路径。Claude Code 由使用者按其许可单独安装。本仓库不提供它的专有程序。

[群服务接口与测试](chat/README.md) · [上游移动端复测](tests/UPSTREAM-MOBILE.zh-CN.md) · [逆向与兼容验证工具](docs/TOOLS.zh-CN.md) · [开源范围与差距清单](docs/UPSTREAM.zh-CN.md) · [上游源码版本](UPSTREAM.json)
