# 上游手机端协议互通实测

2026-11-30，Cindy v0.1.150 的手机端聊天与订阅代码在 Node 中连接到本仓真实运行的群聊服务。两份文件均从上游固定提交构建，测试入口先核对发布版的 Git blob。客户端实际发出 10 个 HTTPS 请求，全部返回 HTTP 200；通过 WSS 收到了一条已落库消息的实时事件。

| 直接运行的上游文件 | 固定版本 | 验收结果 |
| --- | --- | --- |
| [chatServerClient.ts](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/mobile/src/chat/chatServerClient.ts) | Git blob `11ed96bd97cb4fd939450dd754ae7922e071bccf` | `me` 读取本人，`list` 发现新群，`send` 发送带点名的文本并重试，第二个同账号客户端实例通过 `history` 仅看到一份消息，`message` 读到相同的消息详情。 |
| [chatServerSubscription.ts](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/mobile/src/chat/chatServerSubscription.ts) | Git blob `d418f57bd0707777d2199ebf2db19a6b930c5fd0` | 通过真实 WebSocket 认证并校验当前身份，按快照游标订阅群。另一实例发言后收到了 `message.created`，事件中的消息编号正确，游标前进。 |

复现时使用 Python 3.12.4、aiohttp 3.14.5、Node.js 24.13.0、esbuild 0.25.12、OpenSSL 3.2.1。在 Python 虚拟环境中，从本 fork 的根目录运行以下命令。将 Node、OpenSSL、esbuild 放在命令搜索路径中；若可执行文件在其他位置，分别传入 `--esbuild` 和 `--openssl`。

```sh
python -m pip install -r selfhost/chat/requirements.txt
python selfhost/tests/upstream_mobile.py --upstream .
```

`--upstream .` 指向当前仓库。测试要求标签 v0.1.150 对应提交等于当前 HEAD 或是它的祖先，再针对工作树里实际参与构建的两份手机端源码计算 Git blob 标识，按 Git 文本约定统一行尾。这样在 fork 上增加后端提交后仍然能验收；如果改动了上面的客户端文件，脚本会指出不匹配的文件。浅克隆若缺少连接两者的提交记录，请先补全相应 Git 历史。

程序建立临时 SQLite 数据库，以随机端口监听本机回环地址，签发限期一天的本机 TLS 测试证书。只有测试子进程信任这张证书。建群和登记伙伴通过服务端真实 HTTP 接口准备；上游客户端的请求构造、响应处理和 WebSocket 订阅使用原代码。Node 提供真实网络传输，独立于应用登录流程；翻译、Markdown 展示、媒体缓存使用遇调用即失败的测试替身。程序退出时清理数据与证书。

首轮联调定位并修复了 WSS 欢迎帧缺少已认证 `actorId` 导致上游客户端断开的错误。修复后的结果摘要为 `PASS`。证据范围覆盖这五个方法和一个实时订阅；Android 安装包、手机界面与推送、真实模型执行、所有上游 API，以及长时离线恢复均需另行验收。

## 后续群消息表情实测

同一份未修改的移动客户端使用 `react` 添加和撤回表情，另一个客户端查看了表情汇总，真实 WSS 同步收到 `reaction.changed`。扩展后的测试共发起 14 次 HTTPS 调用，全部返回 200。独立 HTTP 回归还核对了两个身份的计数与个人选中状态、页面翻动、幂等重试、跨群权限与重开数据库后的读取。以下记录仍以协议模块为验收范围。
