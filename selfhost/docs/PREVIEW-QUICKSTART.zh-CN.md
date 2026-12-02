# 本机可体验预览（中文快速启动）

这份预览直接启动仓库里已有的自建登录与群聊后端 `selfhost/chat/server.py`，不另做聊天界面，也不连接任何上游 Cindy 服务。它只监听回环地址 `127.0.0.1`，把账号、SQLite 数据库和日志放在一个独立目录里，便于在一台机器上重复启动、停止和验收。

当前可用的是一套**后端预览**：账号、群、消息、任务队列、执行提交和重启持久化都能实际操作。原版 Host/Web 界面的构建产物不在本工作区，原因见文末「浏览器与桌面界面」。不要把它当成对外服务开放。

## 1. 准备 Python 环境

需要 Python 3.11 或更新版本。以下命令在仓库根目录执行。已有虚拟环境时直接使用，不要安装到系统全局。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r selfhost/chat/requirements.txt
```

启动器本身只使用 Python 标准库；后端需要 `aiohttp` 和 `PyJWT`。如果依赖装在别处，在 `init` 时用 `--python /path/to/python` 或环境变量 `CINDY_PREVIEW_PYTHON` 指定，选择会记入预览配置，后续 `start` 沿用。

## 2. 创建独立预览目录和自己的账号

选择一个仓库之外、位于 data3 的目录。下面只是一个示例，可以换成你自己的路径：

```sh
export CINDY_PREVIEW_HOME=/media/data3/dengkw/projects/cindy-selfhost-work/preview/release
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3018
```

`init` 会：

- 创建 `CINDY_PREVIEW_HOME`，权限 `0700`；
- 用现有 `init-user` 命令创建一个**只属于这次输入的名字**的本地账号；不会使用演示账号或共享凭据；
- 把本地 bootstrap 令牌写入 `account.json`（权限 `0600`），命令输出里不会打印令牌；
- 把端口、区域和路径写入 `config.json`。

想改用邮箱验证码登录时，可加 `--email you@example.org`。这种方式需要在启动时提供自己的 `OPEN_CINDY_SMTP_*` 配置，且没有 bootstrap 令牌，后面的 `smoke` 不能使用。首次体验建议使用上面的本地账号。

## 3. 启动、健康检查和停止

```sh
python selfhost/deploy/preview-release.py start
python selfhost/deploy/preview-release.py status     # 或 health
python selfhost/deploy/preview-release.py logs --lines 40
python selfhost/deploy/preview-release.py stop
```

`start` 等 `/api/auth/providers` 和需要令牌的 `/v1/me` 都应答后才返回成功；进程号、端口和日志路径记录在 `run.json`。`status` 同时检查进程、HTTP 健康、账号身份和服务能力。`stop` 只停止这个预览目录记录的进程，并确认端口已关闭。

常用参数：

```sh
# 机器可读输出
python selfhost/deploy/preview-release.py status --json

# 换一个回环端口（初始化时设定）
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3123

# 指定后端 Python
python selfhost/deploy/preview-release.py init --name "你的名字" --python .venv/bin/python
```

## 4. 一条命令验收真实后端链路

先保持服务运行，再执行：

```sh
python selfhost/deploy/preview-release.py smoke
```

`smoke` 使用本地令牌通过真实 HTTP 完成：

1. 读取 `/v1/me`，确认账号；
2. 登记一个只属于这个账号的伙伴 `Preview Runner`；
3. 创建一个群；
4. 发一条明确点名该伙伴的消息；
5. 通过 `POST /v1/executions/claim` 从任务队列领取执行；
6. 提交完成的文本结果；
7. 读回群消息，确认原消息和伙伴回复都在。

结果写入预览目录的 `smoke.json`，不包含令牌。这里的执行者是按协议接入的合成执行器，不是真实模型。停止再启动后可以用下面命令复核消息仍在：

```sh
python selfhost/deploy/preview-release.py restart
python selfhost/deploy/preview-release.py smoke --check
```

## 5. 可选能力开关

默认保持后端原有行为。初始化时可以显式打开发布分支中的群 Cindy 和单发言人队列：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" \
  --single-speaker --group-assistant
```

- `--single-speaker` 声明 `groupSingleSpeaker`，群内多伙伴按队列依次回答；
- `--group-assistant` 给每个新群加入公共 Cindy；
- `--group-assistant-device` 只在同时打开 `--group-assistant` 时可用，需要由成员自己的电脑执行 Cindy 的任务。

打开后 `status --json` 的 `capabilities` 会显示相应能力。当前预览的 `smoke` 仍然用普通伙伴验证任务队列，不驱动 Cindy。

## 6. 隔离与安全边界

- 服务只绑定 `127.0.0.1`；`status`/测试会核对监听地址，不开放公网入口。
- 预览目录独立于仓库和任何正式数据目录。不要把它指向生产数据库或正式用户资料。
- 启动器不会把 `OPEN_CINDY_SMTP_*` 传给本地账号预览，避免误用生产邮件配置；只有 `init --email` 的预览才显式继承这些变量。
- 令牌只存在 `0600` 的 `account.json`；日志和 `status`/`smoke` 输出都不包含令牌。
- 不要转发 `3018` 端口到公网。需要给只允许出站的客户端使用时，按[单 IP HTTPS 入口](README.zh-CN.md)另行部署，且自行完成证书和访问控制。
- 所有临时测试目录、数据库和日志都放在 data3；测试入口会自动使用 `TMPDIR`。

预览目录结构：

```text
$CINDY_PREVIEW_HOME/
  account.json        账号与本地令牌（0600）
  config.json         端口、区域和能力开关
  run.json            当前进程信息
  smoke.json          最近一次 smoke 结果
  data/preview.sqlite 账号、群、消息和任务
  logs/server.log     后端日志
```

## 7. 浏览器与桌面界面

这个检出没有原版 renderer 构建产物，因此预览只提供后端 HTTP/WS 接口，`status` 会显示 `webUi.rendererPresent: false`。这不是后端故障。原版网页群聊需要：

1. 完整 monorepo 依赖（本工作区是稀疏检出，没有根 `node_modules`）；
2. 按[原版网页群聊配置](../docs/WEB-GROUPS.zh-CN.md)生成 `apps/desktop/.vite/renderer/main_window/index.html`；
3. 自建入口使用 TLS；原版 Host 的 `CINDY_SELFHOST_WEB_ORIGIN` 明确要求 HTTPS，而本预览是回环 HTTP；
4. 按[原生配置说明](../docs/NATIVE-PROFILE.zh-CN.md)和[单 IP HTTPS 入口](README.zh-CN.md)准备客户端包与证书。

在补齐以上构建产物之前，请把本预览当作可验证的启动、账号、群聊和任务后端；不要声称原版浏览器或桌面界面已经可直接打开。

## 8. 故障排查

| 现象 | 处理 |
| --- | --- |
| `端口 ... 已被占用` | 用 `--port` 换一个回环端口；不要停止不认识的进程 |
| `缺少 aiohttp 或 PyJWT` | 激活装有 `selfhost/chat/requirements.txt` 的虚拟环境，或用 `--python` 指定 |
| `预览目录尚未初始化` | 先执行 `init --name "你的名字"` |
| `smoke` 提示没有本地令牌 | 该账号是 `--email` 账号；用本地账号另建一个预览目录 |
| `status` 返回码 3 | 服务未运行或不健康；运行 `start`，再查看 `logs` |
| 启动后立刻失败 | 查看 `logs --lines 40`；先确认端口和依赖 |
| 想重来 | 先 `stop`，再换一个 `CINDY_PREVIEW_HOME`；不要删除正在运行的数据库 |

验收命令（使用本机已有虚拟环境，临时目录放在 data3）：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-e2e \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
python selfhost/tests/preview_release_e2e.py -v
```

这套测试会用真实 HTTP、SQLite、WebSocket 无关的任务领取/提交路径和两次启动验证：健康、账号、建群、消息、任务、权限、回环监听、重启持久化和干净停止。
