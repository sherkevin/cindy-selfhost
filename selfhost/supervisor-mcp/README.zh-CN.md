# 项目负责人从群外操作

本机 MCP 客户端可以通过此适配器创建项目群、指定 Leader、派单、读群聊及审核结果。MCP 是客户端调用工具的标准协议。这里使用标准输入输出连接工具进程，进程按配置访问自建 HTTP API。每个进程绑定一个项目，具体权限取决于管理员发给它的项目凭据。[群外接口及凭据设置](../chat/SUPERVISOR.md) · [MCP 官方说明](https://modelcontextprotocol.io/docs/develop/build-server)

在本目录运行 `npm ci --ignore-scripts`。在支持本机 MCP 的客户端中配置命令 `node`，参数填写本目录 `server.mjs` 的绝对路径，再给该进程设置以下环境变量。

| 变量 | 填写内容 |
| --- | --- |
| `CINDY_SELFHOST_ORIGIN` | 自建服务的 HTTPS 源地址。回环开发环境也可用 `http://127.0.0.1:3018`。 |
| `CINDY_SELFHOST_PROJECT` | 管理员创建项目时返回的 UUID。 |
| `CINDY_SELFHOST_GRANT_FILE` | 只允许该进程及管理员读取的凭据文件绝对路径。保持凭据文件在仓库外，Windows 使用仅当前用户可读的目录。 |

列群和完整历史支持分页。每次新写操作选择一个新的 `operationId`；同一操作因超时重试时复用原值。审核记录由服务保留项目凭据的身份。用 MCP 做的审核显示为服务审核，独立人工审核走个人邮箱登录。[独立审核设置](../chat/SUPERVISOR.md)

## 实测

需要从另一台机器连接时，可使用带浏览器授权的 HTTPS 入口。它按登录账号和客户端映射到项目，支持同样的 11 个工具。[远程接入和复测](REMOTE.zh-CN.md)

在 fork 根目录、装好群聊依赖和本目录 npm 依赖后执行：

```sh
python selfhost/tests/supervisor_mcp.py
```

官方 MCP SDK 创建的客户端发现 11 个工具，创建一个群，重复提交同一笔派单后群内只有一条任务。随后测试关闭负责人客户端与工具进程，由独立 HTTP 测试执行器领取、回帖并完成。重新启动 MCP 后读到完成状态、回帖和审核记录。实测输出为 `{"result":"PASS","tools":11,"clientRestarted":true,"independentReview":"service"}`。这次在回环网络运行。公网 ChatGPT 工作区连接、自主模型执行及两小时运行另有验收项。
