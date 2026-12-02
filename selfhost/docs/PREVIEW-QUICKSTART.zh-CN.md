# 本机可体验预览（中文快速启动）

这个预览启动仓库里已有的自建登录与群聊后端 `selfhost/chat/server.py`，并默认在同一台机器上再启动一个**明确标注为后备的最小浏览器界面**。它不另建聊天后端，也不连接任何上游 Cindy 服务；浏览器、后端和界面都只使用回环地址。

第一次安装后从登录到第一个群和伙伴的逐步操作见[首次运行引导](PREVIEW-FIRST-RUN.zh-CN.md)。

预览有两种模式，页头会明确标注：

- **测试模式**（默认）：手动合成的领取/完成，只验证 UI、消息和任务队列，不调用模型。
- **真实模式**（`init --real` 显式打开）：启动器用现有 supervisor/runner CLI 预配置一个项目和多个命名真实伙伴，每个伙伴有自己的项目级 runner 授权、配置和 `preview_agent.py` 进程。模型路由使用**凭证引用** （元数据 `model_env = "inherit"`；runner 实际配置 `model_env: true`）：启动/重启时从父进程环境继承已授权的 `ANTHROPIC_*`，预览不读取、不复制、不落盘任何真实网关地址或令牌。没有手动领取/完成按钮。

真实模式当前链路（凭证引用合同）：

- 用本次启动的配对码登录本机界面；
- 从启动器预配置的多个真实伙伴中选择一个或多个，创建/选择项目群；
- 发送任意安全文字任务；每个选中伙伴各收到一条真实项目派单；
- 每个伙伴的 `preview_agent.py` 通过现有项目 runner 授权领取自己的任务，并使用同一固定模型；
- 每个伙伴有独立的 runner 进程、状态目录、会话和回执；
- 停止/重启时逐个校验并停止/重启 runner；状态目录保留后，同一伙伴在同一群/话题继续使用同一原生会话；
- 浏览器看不到 manager/runner 凭据；它们只在预览目录的 `0600` 文件中，由本地服务进程读取。

**实际集成验收：** 2026-12-02 总控已通过真实回环界面 HTTP → 原生 Claude Code → 指定 DeepSeek 网关的四项任务，初始两位伙伴、界面新增第三位、重启三个 runner、会话隔离及同会话恢复均通过。证据见 `selfhost/tests/controller-preview-integration-20261202.json`。这不是原版 GUI、物理跨机或生产部署验收。

最小界面复用现有 Web 群聊适配器 `apps/host/src/selfhost-web-groups.mjs`（测试模式投影），真实模式则使用现有 supervisor 项目 API 与 `preview_agent.py`。它**不是**原版 v0.1.150 renderer。原版 renderer 的构建前置条件见文末。

## 1. 准备环境

需要 Python 3.11 或更新版本。浏览器界面还需要 Node 18 或更新版本。以下命令在仓库根目录执行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r selfhost/chat/requirements.txt
```

启动器本身只用 Python 标准库；后端需要 `aiohttp` 和 `PyJWT`。如果依赖装在别处，在 `init` 时用 `--python /path/to/python`，选择会记入配置；Node 用 `--node /path/to/node` 或 `CINDY_PREVIEW_NODE`。没有 Node 时仍可用 `--no-ui` 只跑后端。

## 2. 初始化自己的账号

每个新数据目录只初始化一次。要使用真实模型，请直接执行下方「多伙伴真实模式」的初始化命令。默认模式和真实模式可以分别使用两个目录。

```sh
export CINDY_PREVIEW_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/aindy/preview"
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3018
```

`init` 会创建权限 `0700` 的独立目录，用现有 `init-user` 创建一个只属于输入名字的本地账号，把令牌写入 `0600` 的 `account.json`（不会打印），并准备一个相邻的回环界面端口。输出里的 `ui.enabled`、`ui.url` 和 `nodeFound` 说明界面是否可用。

如果需要指定界面端口：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3018 --ui-port 3019
```

只想跑后端：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" --no-ui
```

`init --email` 只登记邮箱身份，并会自动关闭最小界面：该账号没有本地 bootstrap 令牌，而且预览不读取 SMTP，验证码无法投递。预览登录请使用本地账号 + 配对码；正式邮件登录请走已有部署路径。

### 多伙伴真实模式（显式 opt-in，凭证引用）

以下命令使用本地安装的 Claude Code、操作员已授权的 DeepSeek 网关和固定模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`。`init` **不需要也不读取**模型凭据；在 `start`/`restart` 时由父进程环境继承，缺少时拒绝启动：

```sh
export ANTHROPIC_BASE_URL='http://127.0.0.1:<你的网关端口>'
export ANTHROPIC_AUTH_TOKEN='...'          # 或 ANTHROPIC_API_KEY
```

初始化时指定原生 Claude Code 路径，并用 `--partner` 重复声明多个命名伙伴：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" \
  --real --claude "$(command -v claude)" \
  --partner "Engineer A" --partner "Reviewer B"
```

`init --real` 会：

- 用现有 supervisor/runner CLI 创建一个项目、多个项目伙伴，并为**每个伙伴**签发独立 runner 授权；另签发一个 manager 凭据供本地界面使用；
- 把 manager/runner 凭据分别写入 `0600` 文件；浏览器永远看不到它们；
- 写 `runner/model-settings.json` 为**凭证引用**：`{"model": "...", "model_env": "inherit", "env": {}}`；
- 写每个伙伴的 `runner/partners/partner-N/runner.json`，包含 `model_env: true`、伙伴角色和固定模型，不含任何网关或令牌；
- 用 `preview_agent.py --check-config` 验证配置结构、原生路径和模型名；此时不连接网关。启动时执行完整检查。

运行中的真实预览可以从界面添加新的命名伙伴：界面通过预览目录内一个 `0600` 的文件系统 Unix 套接字（`runner/hot-add.sock`，父目录 `0700`）调用 `preview-release.py add-partner`，登记项目成员、签发独立 runner 授权、写配置，并在预览正在运行且继承环境可用时**立即启动新伙伴的 runner**，不改动已有 runner。控制器在已验证的预览目录内 `chdir` 后用相对短路径绑定，并检查连接进程与自身同 uid；不监听 TCP。预览未运行、使用 `--no-runner` 或热控制器不可用时，界面走串行化的 `add-partner --no-runner` 冷添加路径：不读取 `run.json`、不检查热状态、不做进程探测、不读取模型环境，只写配置并如实返回 `restartRequired`。启动新 runner 失败或缺少继承环境时会回滚这次新增的伙伴配置，已有 runner 保持运行。`add-partner`、`start`、`stop`、`restart` 共用同一个跨平台文件锁（POSIX `flock` / Windows `msvcrt`）；没有受支持锁时 fail-closed；冷添加只使用独立的伙伴添加锁。

不含凭据的 `model-settings.json` 元数据（本启动器已按此写入并测试）：

```json
{
  "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
  "model_env": "inherit",
  "env": {}
}
```

- `model-settings.json` 只记录元数据；每个 `runner.json` 声明布尔值 `model_env: true`，不同时配置 `settings_file`；
- 启动器把继承的模型网关环境传给真实 runner 和受同一用户权限保护的热添加控制器。浏览器界面进程不接收这些变量；
- runner 在 `model_env == true` 时直接从继承环境解析路由，不得读取、写入或打印网关凭据文件；
- 继承环境缺失时，启动器在创建任何进程前 fail-closed；runner 侧也应拒绝执行。

`init` 不要求 shell 已有 `ANTHROPIC_*`，但会报告 `modelEnvStatus`。`start`/`restart` 在启动任何进程前检查这些变量；缺失时以退出码 2 拒绝启动，且不会生成 `run.json` 或遗留进程。初始化使用 `--check-config`；启动、重启和新增 runner 使用 `--check`，会解析继承环境但不连接供应商。

真实模式不允许 `--email` 或 `--no-ui`；它需要本地 bootstrap 账号和浏览器界面。模型名固定，不接受其他模型。`start --no-runner` 只启动后端和界面，用于检查项目/伙伴/派单界面，不会调用模型。

## 3. 启动并打开浏览器

```sh
python selfhost/deploy/preview-release.py start
```

真实模式启动时，父进程环境必须提供 `ANTHROPIC_BASE_URL` 和令牌；这些值只会传给 runner 进程环境，不写入任何文件或日志。

成功时终端会打印：

- 后端地址，例如 `http://127.0.0.1:3018`；
- 最小浏览器界面地址，例如 `http://127.0.0.1:3019`；
- 本次启动的**配对码**。

用浏览器打开界面地址，输入配对码即可登录。配对码只用于这一次启动，保存在预览目录的 `ui-code`（`0600`）。运行中的服务沿用当前配对码，新启动的服务生成新码。执行 `restart` 会更换配对码。使用 `--json` 时配对码不会进入 JSON 输出；从 `ui.pairingCodeFile` 指向的文件读取。

界面上的操作：

1. **伙伴**：测试模式可输入名称后点「添加」；真实模式也可以添加新的真实伙伴。预览正在运行且继承模型环境可用时，新 runner 会立即启动，已有 runner 不受影响；预览未运行、`--no-runner` 或平台不支持热添加时只写配置，下一次 `restart` 启动。添加失败会回滚新伙伴，已有 runner 保持运行。不能删除伙伴。
2. **群**：输入群名、勾选伙伴后点「建群」。真实模式默认勾选全部真实伙伴，并只允许这些伙伴。
3. **消息**：在群视图输入文字并发送。真实模式不勾选伙伴时派给群内全部真实伙伴；勾选子集时只派给选中伙伴。
4. **任务**：
   - 测试模式：右侧任务面板可点「领取」/「完成」提交合成文本，用于验证任务链路；**不调用模型**。
   - 真实模式：面板只显示每个伙伴的真实任务状态，没有领取/完成按钮。每个伙伴的 `preview_agent` 自动领取自己的任务；回复进入时间线。任务可能需要几秒到几十秒。

界面每约 1.2 秒（真实模式）或 1.8 秒（测试模式）轮询当前群的消息和任务，没有额外 WebSocket。

## 4. 后端健康、日志、停止

```sh
python selfhost/deploy/preview-release.py status     # 或 health
python selfhost/deploy/preview-release.py logs --lines 40
python selfhost/deploy/preview-release.py stop
```

`status` 同时检查后端进程、`/api/auth/providers`、需要令牌的 `/v1/me`、界面 `/api/health`、真实模式下的热添加控制器和每个伙伴的 `preview_agent` 进程；返回 JSON 时包含 `ui.*`、`hotAdd.*`、`real.partners`、`real.runners[*]`、`real.modelEnvStatus` 和原始 renderer 检测结果 `webUi.rendererPresent`。`stop` 依次停热添加控制器、全部真实 runner、界面、后端，并确认端口关闭。`--no-runner` 只用于配置/界面验证，状态会标记为 disabled。

常用参数：

```sh
# 强制界面 / 只跑后端（测试模式）
python selfhost/deploy/preview-release.py start --ui
python selfhost/deploy/preview-release.py start --no-ui
python selfhost/deploy/preview-release.py restart --no-ui

# 机器可读
python selfhost/deploy/preview-release.py status --json
```

## 5. 后端协议级验收

保持服务运行，再执行：

```sh
python selfhost/deploy/preview-release.py smoke
```

`smoke` 不经过浏览器，直接用本地令牌通过真实 HTTP 完成：读 `/v1/me`、登记伙伴、建群、发点名消息、领取任务、提交完成、读回回复。结果写入 `smoke.json`，不含令牌。停止再启动后可复核：

```sh
python selfhost/deploy/preview-release.py restart
python selfhost/deploy/preview-release.py smoke --check
```

真实模式的凭证引用/多伙伴验收（合成环境，不连接真实网关，不调用模型）：

```sh
python selfhost/tests/preview_release_real_e2e.py -v
```

测试覆盖：缺少继承环境时 fail-closed、模型元数据不含凭据、两个命名伙伴的项目/群/派单、`--no-runner` 下真实项目派单进入队列、从 UI 新增第三个命名伙伴、运行中即时新增伙伴并保留已有 runner、新 runner 领取任务、重复名称重试幂等、并发添加串行化、add 与 stop 共用生命周期锁且不会复活进程记录、热控制器被杀后回退串行冷添加并返回 restartRequired、显式冷添加不读取 run.json/热状态/进程且不创建 lifecycle.lock、Linux 进程身份按 NUL argv 匹配完整 `--home`/`--socket` 值对（含空格、同前缀其它 profile 和重复选项均判 unverified）、失败添加只回滚本次新增且不会停止复用的已有 runner、已提交后输出失败不回滚已发布记录、失败插入只删除本次精确 grant/本次创建的 project 链接并保留其它 grant、adopted enabled actor 和 prior records、不支持文件锁时 fail-closed、`restart` 后新增伙伴 runner 启动、独立生命周期和干净停止、热控制器套接字为 `0600` 且界面进程不继承网关、Windows 存活/命令行探测使用 Win32/PowerShell 且不调用 `os.kill`、合成环境只出现在 runner/控制器进程环境而不出现在任何文件/JSON/命令行/日志中。测试使用合成值 `http://127.0.0.1:9` 和固定假令牌，不会连接真实网关；真实 DeepSeek 热添加回归由独立的 opt-in live 测试覆盖。

## 6. 隔离与安全边界

- 后端硬编码绑定 `127.0.0.1`；界面 Node 服务也只监听 `127.0.0.1`。测试读取 `/proc/<pid>/net/tcp` 核对监听地址，不开放公网端口。
- 浏览器只拿到 HttpOnly、SameSite=Strict 的配对会话 Cookie；bootstrap 令牌和配对码都不进入页面或日志。配对码文件、账号文件和日志权限均为 `0600`。
- **预览完全不继承 `OPEN_CINDY_SMTP_*`**：即使 `init --email` 登记了邮箱身份，后端启动时也不会拿到 SMTP 配置，不会发送真实邮件，`/api/auth/providers` 会显示 `email: false`。邮箱选项只登记身份；预览登录请使用本地账号 + 配对码。
- 启动器使用最小环境变量集合，不继承代理变量；界面进程只调用回环后端。
- 真实模式使用环境引用：每个 `runner/partners/partner-N/runner.json` 使用唯一的 `model_env: true`，不配置 `settings_file`；`runner/model-settings.json` 只保留不含凭据的元数据。启动/重启/即时新增 runner 时从父进程环境继承 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN`（或 `ANTHROPIC_API_KEY`），只传给 runner 进程；缺少时 fail-closed。预览不读取、不复制、不落盘真实网关值。
- manager 凭据写入 `runner/partners/manager.token`（`0600`）；每个伙伴的 runner 凭据写入 `runner/partners/partner-N.token`（`0600`）。浏览器只持有配对 Cookie，永远看不到这些凭据；界面 Node 进程只在内存中使用 manager 凭据，**不接收模型网关值**。
- 热添加由启动器创建的私有控制器处理；它只在预览目录的 `0700` 子目录中绑定 `0600` 文件系统 Unix 套接字（相对路径，避免 sockaddr 长度限制），检查 profile 所有者和权限，并在 Linux 上通过 `SO_PEERCRED` 只接受同 uid 连接。它继承模型环境并只把环境传给短命的 `add-partner` 子进程；界面 HTTP 服务通过该套接字转发请求，不接触网关值。Linux 上进程归属检查按 `/proc/<pid>/cmdline` 的 NUL 参数逐个匹配控制器脚本、完整的 `--home` 值对和 `--socket` 值对（路径含空格也保持单 token），拒绝重复/歧义选项及同前缀的其它 profile。没有可靠 argv 证明的平台一律不判 verified，冷添加不受影响。热控制器不可用（平台/启动失败/被杀）时，界面回退到无模型环境的串行冷添加，返回 `restartRequired: true`。
- Windows 上不使用 `os.kill(pid, 0)` 判断存活：使用 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess`，命令行为通过非变异的 PowerShell `Get-CimInstance Win32_Process` 读取。若 PowerShell 不可用或无法证明进程身份，生命周期操作 fail-closed；显式冷添加仍绕过所有进程探测并可用。本仓库只在 Linux 上实测真实生命周期，Windows/非 Linux 路径由单元测试覆盖，未在 Windows 主机执行。
- 冷添加/失败回滚只删除本次 attempt 的精确 grant id 和本次创建的 `control_bots` 链接，再做 schema 引用审计。若 actor 已被同项目第二个 grant、其它项目链接或消息/工作/成员采用，则保留 actor 为启用状态并保留链接，不全局 disable；无其它引用时才删除 actor。已发布后的输出失败不会回滚记录；重复名称重试幂等。
- 真实模式没有手动 claim/complete 路由；界面 API 会返回 `REAL_MODE_MANUAL_EXECUTION_DISABLED`。只有现有 `preview_agent.py` 能通过项目 runner 授权领取并提交。
- 运行记录里的进程（后端、界面、热添加控制器、每个真实 runner）必须由 `/proc/<pid>/cmdline`（或 `ps`）证明属于本预览；如果进程无法验证，`stop`/`start`/`restart` 会拒绝发送信号或覆盖记录，绝不会“尽力停止”一个未验证的 PID。
- 预览目录独立于仓库和正式数据。不要把 `3018`/界面端口转发到公网；需要给只允许出站的客户端使用时，按[单 IP HTTPS 入口](../deploy/README.zh-CN.md)另行部署。

目录结构：

```text
$CINDY_PREVIEW_HOME/
  account.json        账号与本地令牌（0600）
  config.json         端口、区域、能力、Node、界面开关和真实模式引用
  run.json            后端、界面、热添加控制器和真实 runner 进程信息
  lifecycle.lock      add/start/stop/restart 共用锁（0600）
  ui-code             本次启动的浏览器配对码（0600，停止时删除）
  smoke.json          最近一次后端 smoke 结果
  data/preview.sqlite 账号、群、消息和任务
  logs/server.log     后端日志
  logs/ui.log         最小界面日志
  logs/hot-add.log    私有热添加控制器日志（脱敏）
  runner/hot-add.sock 热添加控制器 Unix 套接字（0600，仅同 uid 可用）
  logs/runner-1.log, runner-2.log, ...  每个真实伙伴的 runner 日志（脱敏事件）
  logs/runner-N-receipt.jsonl          每个伙伴的脱敏回执
  runner/model-settings.json           不含凭据的模型元数据（0600）
  runner/partners/manager.token        项目 manager 凭据（0600，仅界面服务读取）
  runner/partners/partner-N.token      每个伙伴的 runner 凭据（0600，仅对应 preview_agent 读取）
  runner/partners/partner-N/runner.json 每个伙伴的 runner 配置（无令牌）
  runner/partners/partner-N/state/     每个伙伴的原生会话持续状态（0700）
```

## 7. 浏览器界面

`start` 提供的后备界面可以直接在浏览器打开。总控在 Linux 上使用 Chromium 153 登录，创建了包含工程师与审核员的群，点名派单，并在群内看到了真实 DeepSeek 回复和任务完成状态。[验收记录](../tests/controller-preview-integration-20261202.json)

如需从自己的电脑使用 SSH 服务器上的预览，在电脑上打开一个终端，用你的服务器 SSH 名称替换 `my-server`。以下命令将同一个界面端口映射到本机。

```sh
ssh -L 127.0.0.1:3019:127.0.0.1:3019 my-server
```

在打开的远端终端读取初始化时所选数据目录内的 `ui-code`。保持 SSH 窗口打开，在自己的浏览器访问 `http://127.0.0.1:3019/`，输入配对码。自定义界面端口时，请将命令中两处 `3019` 和浏览器地址一起改为实际端口。

原版 v0.1.150 界面使用单独的 renderer 构建和 Host 服务。自建配置、HTTPS 来源和登录步骤见[原版 Web 群聊说明](WEB-GROUPS.zh-CN.md)。

## 8. 故障排查

| 现象 | 处理 |
| --- | --- |
| `端口 ... 已被占用` | 用 `--port`/`--ui-port` 换回环端口；不要停止不认识的进程 |
| `缺少 aiohttp 或 PyJWT` | 激活装有 `selfhost/chat/requirements.txt` 的虚拟环境，或用 `--python` 指定 |
| `浏览器界面未启动` / `nodeFound: false` | 安装 Node 18+，或只使用后端；`--no-ui` 可显式关闭 |
| `真实 runner 需要在 start/restart 时继承 ANTHROPIC_BASE_URL...` | 在启动 shell 中设置已授权的 `ANTHROPIC_*`；工具不会读取文件或打印这些值 |
| `真实 runner 配置检查失败` | 检查 `--claude` 是否为原生 ELF、模型设置文件是否为 `0600`、模型名是否精确 |
| 真实任务一直 `queued` | 查对应 `logs/runner-N.log` 和 `status`；确认该伙伴 runner 在运行、后端健康、项目授权未过期 |
| 新增伙伴后 `runnerStarted: false` | 预览未运行、使用了 `--no-runner`，或即时启动失败已回滚；运行 `restart` 启动全部已配置 runner |
| 界面提示冷添加 `restartRequired: true` | 热控制器不可用或使用了 `--no-runner`；伙伴已写入配置，运行 `restart` 启动其 runner |
| Windows 上生命周期提示进程无法验证 | PowerShell/Win32 查询不可用或命令行不匹配；stop/start 会 fail-closed，显式冷添加/restart 仍按平台能力工作 |
| 界面提示 `另一个预览生命周期操作正在进行` | 另一个 add/start/stop/restart 持有生命周期锁；等待完成后重试 |
| 两个 UI/CLI 同时添加伙伴 | 文件锁会串行化；等待一个完成后再看结果，不会生成重复索引 |
| 真实任务 `failed` | 模型/网关/原生 CLI 错误会结束该任务，不会伪造回复；重新发一条任务即可，不会自动重试已可能计费的调用 |
| 真实模式停止时正在执行任务 | 先等回复完成再 `stop`；停止会终止 runner，未写回的结果不会进入群，原生子进程可能自行结束 |
| 只想检查多伙伴界面/派单 | `start --no-runner`；不会启动 runner，也不会调用模型 |
| `--real` 与 `--email`/`--no-ui` 同时使用 | 真实模式需要本地 bootstrap 账号和浏览器界面；二者不能组合 |
| 配对码无效 | 从当前目录的 `ui-code` 读取配对码；需要换码时执行 `restart` |
| `smoke` 提示没有本地令牌 | 该账号是 `--email` 账号；用本地账号另建预览目录 |
| `无法验证` | 运行记录里的 PID 不能被证明属于本预览；不要强行删除正在使用的数据库，先人工核对 |
| `status` 返回码 3 | 后端或界面未运行/不健康；运行 `start`，再查看 `logs` |
| 想重来 | 先 `stop`，再换一个 `CINDY_PREVIEW_HOME` |

在已激活的虚拟环境中运行以下命令。可通过 `TMPDIR` 指向已有的项目盘临时目录。

```sh
python selfhost/tests/preview_release_e2e.py -v
```

测试覆盖：后端健康、身份、回环监听、界面 HTML、错误/正确配对码登录、伙伴/群/消息/任务领取与完成、后端 smoke、干净停止、重启持久化、可选能力，以及无法验证的 PID 不会被停止、邮箱预览不会继承或使用 SMTP。真实模式的凭证引用、多伙伴及热添加夹具测试见第 5 节；既有真实模型验收结果见 `selfhost/tests/controller-preview-integration-20261202.json`。

### 集成合同

启动器的 `model-settings.json` 只记录不含凭据的元数据。每个 `runner.json` 使用唯一的 `model_env: true`，不同时配置 `settings_file`。初始化使用 `--check-config` 仅核验结构；启动、重启和真实执行仍验证继承的网关环境，缺失时拒绝启动。
