# 原版 Web 界面入口（操作员预览）

`selfhost/deploy/original-web.py` 把**原版 v0.1.150 Web 渲染器**接到一个已经由预览 CLI
建立的自托管项目上：原版 Host 提供页面，原版登录页用自建邮箱验证码登录，群/项目、伙伴和
任务界面读取自建 Chat Server；已有的预览 Claude Code runner 继续用同一队列、租约和
`model_env` 继承契约执行。它不新建后端、不启动备用 HTML 界面，也不提供公网入口。

所有进程只监听 `127.0.0.1`，网页端口首次启动时自动选择并保存；以后同一 profile 沿用该端口。状态记录在
`<profile>/original-web/state.json`（0600），只包含 PID、启动时间、端口、URL、日志目录和
非密钥的模型名，不含访问令牌、模型令牌或 SMTP 密码。

首次启动生成回环 CA/服务器证书时，三个 OpenSSL 子进程只拿到干净子环境（PATH、HOME、
locale、TMPDIR 等），模型与 SMTP 凭据不会进入它们；再次 `start` 复用已有证书，不重新生成。

## 前提

| 项 | 要求 |
| --- | --- |
| 仓库 | 集成后的完整检出，含 `selfhost/deploy/preview-release.py`、`selfhost/chat/server.py`、`selfhost/runner/preview_agent.py`、`apps/host` 与 **已构建** 的 `apps/desktop/.vite/renderer/main_window` |
| Node | Node 22.13+（Host 用），`node_modules/tsx` 已按锁文件安装 |
| 原生 Claude Code | `preview-release.py init --real --claude <绝对路径>` 指向的实际可执行文件；入口只链接、不复制或重打包 |
| 模型 | runner 子进程继承 `ANTHROPIC_BASE_URL` 与 `ANTHROPIC_AUTH_TOKEN`（或 `ANTHROPIC_API_KEY`）。入口不写凭证文件，不打印值，也不传进 Chat Server/Host/TLS 代理 |
| 邮箱投递 | **真实 SMTP**：前台设置 `OPEN_CINDY_SMTP_HOST`、`OPEN_CINDY_SMTP_PORT`、`OPEN_CINDY_SMTP_FROM`，按服务补 `OPEN_CINDY_SMTP_MODE`（`starttls`/`tls`/`loopback`）、`OPEN_CINDY_SMTP_USER`、`OPEN_CINDY_SMTP_PASSWORD`。入口不创建测试邮件服务 |
| 系统钥匙串 | Host 自有账号运行时要解锁 Secret Service（GNOME Keyring）。原版 Web 的登录与群/伙伴界面走自建 `/selfhost-web` 通道，钥匙串未解锁时通常仍可使用，但会出现“正在连接 Cindy 后台服务”的提示；入口不安装钥匙串替身。若页面被该提示挡住，请先解锁登录钥匙串再重启 |

## 一次性准备（操作员）

```sh
# 1) 新隔离 profile：项目、命名伙伴、项目级 runner 授权。--ui-port 是兼容预览 CLI 的
#    必填参数，本入口不使用它（不会启动备用 HTML 界面）。
python selfhost/deploy/preview-release.py init \
  --data-dir /data3/.../profile --name "项目负责人" \
  --port 35120 --ui-port 35121 \
  --real --claude /opt/claude/bin/claude \
  --partner "预览伙伴" --project-name "示例项目"

# 2) 把登录邮箱绑定到同一 owner（actor 见 profile/account.json）。
python selfhost/chat/server.py --db /data3/.../profile/data/preview.sqlite \
  bind-email <owner-actor-id> operator@example.com
```

## 启动

```sh
# 真实 SMTP（按自己的邮件服务填写；不要使用生产凭据）
export OPEN_CINDY_SMTP_HOST=smtp.example.com
export OPEN_CINDY_SMTP_PORT=587
export OPEN_CINDY_SMTP_MODE=starttls
export OPEN_CINDY_SMTP_FROM=cindy-preview@example.com
export OPEN_CINDY_SMTP_USER=cindy-preview@example.com
export OPEN_CINDY_SMTP_PASSWORD='...'

# 已批准的模型入口只供 runner 子进程继承
export ANTHROPIC_BASE_URL='https://...'
export ANTHROPIC_AUTH_TOKEN='...'

python selfhost/deploy/original-web.py start --profile /data3/.../profile
```

首次启动会打印：

- **常用地址**：`http://127.0.0.1:<host-port>/#/bots/groups/<room-id>`，配对后可直接收藏；
- **一次性配对链接**（60 秒）：`http://127.0.0.1:<host-port>/#pair=<code>`；
- **登录邮箱**：第 2 步绑定的地址；
- 项目房间名、PID、日志目录和运行时诊断。

打开配对链接 → 原版连接页完成配对 → 原版登录页输入邮箱 → 收到验证码后登录 → 侧栏中的
项目房间即可收发消息。项目房间不存在时，入口会用已有的 supervisor 接口读取/创建
`--room-name`（默认 `Project room`），不会绕开项目管理权限。

`start` 把子进程置于独立会话后返回；再次运行会拒绝已运行的 profile。若 Host 需要
启动检查所需的引擎二进制，首次加 `--link-harness`（把 profile 的原生 Claude 链接到
`apps/claude-code-bin/<platform>/claude`，该目录已被 Git 忽略）。

拆分检出时（本分支的 Host/渲染器与集成后端不在同一目录）可用
`--repo <Host/渲染器检出> --backend-repo <集成后端检出>`。

## 日常操作

```sh
python selfhost/deploy/original-web.py status --profile <profile> [--json]
python selfhost/deploy/original-web.py pair --profile <profile>     # 重新生成一次性配对链接
python selfhost/deploy/original-web.py stop  --profile <profile> [--json]
python selfhost/deploy/original-web.py logs  --profile <profile>
```

- `status` 校验记录中的 PID 和 Linux `/proc` 启动时间，报告后端/Host 健康、URL、邮箱、端口和
  诊断；不会触碰不属于该 profile 的进程。
- `stop` 只停止 state 中 PID 与启动时间仍匹配的进程；无法匹配的进程不会被误杀。
- 浏览器配对 Cookie 最长 12 小时；过期后用 `pair` 重新生成链接。回环证书有效期为一年。在到期前一周内执行一次 `stop` 和 `start` 会自动续签；以前的两天证书也会在下次启动时更新。服务停止期间房间书签暂时无法访问。再次运行 `start` 并重新配对后，原书签会打开同一房间。

## 失败时的精确诊断

| 现象 | 处理 |
| --- | --- |
| `自建邮箱验证码登录需要真实的 SMTP 投递配置` | 设置上表的 `OPEN_CINDY_SMTP_*`；本入口不提供测试收信服务 |
| `owner 账号还没有绑定邮箱` | 运行入口给出的 `server.py ... bind-email <actor> <email>`；邮箱只用于正常验证码 |
| `原版渲染器未构建` | `pnpm --filter desktop exec vite build --config vite.renderer.config.ts` |
| `Host 源码或 node_modules/tsx 缺失` | 按锁文件安装固定工作区依赖 |
| `原版渲染器启动检查需要一个本机引擎二进制` | 加 `--link-harness`，或按提示手动建立同一链接 |
| `真实 runner 的模型环境缺失` | 前台导出 `ANTHROPIC_BASE_URL` 与令牌变量；只进入 runner 子进程 |
| `Host 自有账号运行时：Unlock the system keyring` | 解锁 GNOME Keyring/Secret Service；自建 Web 群聊通道不依赖它，但会有连接提示 |
| `后端端口 ... 已被占用` | 用空闲端口重新 `preview-release.py init`；不要与旧 profile/演示服务共用端口 |
| Host 退出 | `original-web.py logs` 查看 `host.log`；入口会输出最后日志 |

## 普通用户：新建伙伴 → 关联执行器 → 第一次真实回复

1. **用户在伙伴名册用可见控件新建伙伴**（或认领自己已有的伙伴）。新建后名册/侧栏立即显示执行
   配置状态。未关联时显示：

   ```text
   执行配置：待配置 — 尚未关联操作员批准的模型执行器。请让操作员运行：
   python3 selfhost/deploy/original-web.py link-partner --profile <profile> --partner-actor <actor-id>
   ```

   状态文字和精确命令来自 Host 的只读投影，页面不会因此获得任何项目、模型或 runner 权限。

2. **操作员执行安全关联入口**（用与 `start` 相同的后端 Python 和已批准模型环境）：

   ```sh
   python selfhost/deploy/original-web.py link-partner      --profile /data3/.../profile      --partner-actor <伙伴的完整 actor UUID>
   ```

   入口只接受完整 actor UUID，不接受只按名字选择。它校验目标 actor 是 bot、属于本预览 owner，
   且项目 owner 匹配；`--name` 仅在完全一致且同名唯一时作为额外核对，否则拒绝。随后复用现有
   supervisor 项目批准、runner 授权和预览 runner，写入 0600 的 runner 配置/令牌与关联记录；
   入口已运行时立即启动该 runner，否则下次 `start` 生效。模型网关地址/令牌不会写入关联记录、
   状态文件或页面。

3. **状态变为可运行**，例如：

   ```text
   执行配置：可运行 · tencent-cloud/deepseek-v4.1-flash-1017[1m]（runner #2）
   ```

   用户在原版群头的邀请菜单中把自己的伙伴加入项目房间（这是已有的群成员管理，不新增权限），
   然后在原版输入框 `@` 该伙伴发送任务。真实 preview runner 领取并回复；刷新/重新登录后回复仍在，
   伙伴与执行配置的关联也保留（关联按 actor id，重命名不改变身份）。

4. **账号隔离**：第二个自建账号登录后，伙伴列表不包含第一个账号的伙伴，读取第一个账号的群被拒；
   状态投影只查询当前登录账号自己的 actor。

**真实所缺能力**：自建 Chat Server 的 runner 授权是项目 + bot 作用域的凭据，Web 页面没有创建/
批准项目 bot 或签发 runner grant 的授权端点。为避免页面点选即增权，关联步骤由操作员 CLI 完成，
页面只显示可运行/待配置及原因和精确下一步命令。若要让用户在网页内完成关联，需要后端新增受权的
关联 API（不在本次范围）。SMTP、Host 自有账号钥匙串和模型网关密钥都不进入网页。

**实测证据**（隔离 profile、已批准 DeepSeek 模型、原版 Chromium）：
- 可见控件新建伙伴 `User partner 294618`（actor `48faf62c-d5f8-4842-898e-6f76900a32f6`）；
  关联前侧栏显示“待配置”及精确 link-partner 命令（`task-ui-build/real-e2e/evidence/partner-link.json`，
  截图 `01-partner-needs-config.png`）。
- 操作员 link 后显示“执行配置：可运行 · …（runner #2）”；原版群邀请菜单把该伙伴加入
  `Turn5 room`；`@` 派单后真实模型回复
  `LINK-MX5U8DJB — confirmed, this task reached me.`，作者正是该 actor；刷新后仍可见。
  证据 `partner-reply.json` 与 `01-linked-partner-runnable.png`、`02-linked-partner-invited.png`、
  `03-real-reply-after-refresh.png`。
- 第二账号 `Second user`：伙伴列表为空，读第一个账号的群不成功；截图 `04-second-account.png`。
- 安全关联测试 `selfhost/tests/task_preview_link.py`：**1 test OK（93.0 秒）**，覆盖精确 actor
  关联、重命名保持关联、同名/错误名字拒绝、其他账号伙伴拒绝，以及模型令牌未写入 profile 文件。

## 并发、失败恢复与授权迁移

- **锁顺序**：`start`/`stop`/`restart`、预览 `add-partner`、`link-partner` 对同一 profile
  都先取 `lifecycle.lock`，再取 `runner/partners/.add.lock`。另一操作持锁时会等待后给出明确
  提示；不会并发写 state/config/links。
- **关联幂等**：重复 link 同一 actor 复用同一条 grant、索引和 runner 配置，不会多签；两个
  伙伴并行关联得到不同索引/授权；已占用的索引不会被覆盖。关联记录写入是提交点，提交前失败
  会撤销本次新建的该伙伴授权并回滚其配置/令牌文件；提交后失败只报告 runner 状态，重跑同一
  命令补齐，不影响其他伙伴。
- **撤权/过期**：网页显示“已撤权/已过期”并给出重新 link 的命令；重跑 `link-partner` 只撤销
  该伙伴自己的旧授权并签发一条新授权。运行中的执行器会重新启动以加载新凭据。若现有授权与令牌文件无法对应，操作员需用 `--reconfirm` 明确确认更换。写入关联失败时，原有授权继续有效。
- **旧格式迁移**：缺少 `grantId`/`configPath` 的关联会先用令牌文件哈希匹配原 grant 并补写；
  无法确认时拒绝自动多签并提示 `--reconfirm`，该参数只处理这个伙伴自己的旧授权。
- **可运行判定**：登录账号自己的关联 + 项目/伙伴一致 + grant 存在且未撤销/未过期、已批准、
  模型为操作员批准模型 + 进程 PID/启动时间/命令行确属该 runner 配置。任一不满足都会显示准确
  原因（待运行/未验证/不一致/撤权/过期），不会把旧 PID 或相同编号当成可用；数据库不可读时
  显示“无法核验”，不会假装可运行。
- **浏览器书签**：首次启动的 Host 端口写入 `original-web/browser-port.json`，重启沿用同一
  地址；端口被占用时明确报错并给出处理建议。
- **证书**：距到期不足 7 天会同时续签 CA/服务器证书；所有 OpenSSL 子进程只获得干净环境。

## 验证

```sh
CINDY_PREVIEW_LAUNCHER=<integrated>/selfhost/deploy/preview-release.py \
CINDY_PREVIEW_BACKEND=<integrated> \
CINDY_PREVIEW_PYTHON=<venv>/bin/python \
CINDY_PREVIEW_CLAUDE=<native claude> \
CINDY_TEST_TMP=/media/data3/.../tmp \
python selfhost/tests/task_preview_launcher.py -v
```

本机实测（2026-12-02）：**1 test OK，150.2 秒**。测试新建隔离 profile、绑定合成邮箱、启动入口，
经正常自建邮箱接口请求验证码并从测试用的回环 SMTP 夹具收到 6 位码，然后核对
`status`/`pair`/根 URL，`stop` 并确认 PID 与状态清除；再用同一 profile **重新 start**，核对
已有证书哈希不变（复用、不重新生成）、Host 端口/房间书签不变、进程存活，最后再次 `stop`。回环 SMTP 夹具只在测试进程内，
入口本身仍要求操作员提供真实 SMTP 设置，不发布任何收信服务。

关联生命周期与状态投影的离线回归（不启动 runner、不调用模型）：

```sh
python selfhost/tests/task_preview_association.py -v
node selfhost/tests/task_preview_partner_status.mjs
```

本机实测：关联用例 **1 test OK，30.9 秒**（成功/重复/并行/提交前回滚/丢失写重试/撤权重授权/
旧格式迁移/--reconfirm）；状态投影用例覆盖可运行、待配置、旧格式、项目/模型/授权不符、撤权、
过期、停机、PID/启动时间/命令行不匹配、记录不一致、第二账号隔离与真实 SQL 查询。

证书子进程的离线回归（无网络/后端/浏览器/模型）：

```sh
python selfhost/tests/task_preview_certs_env.py -v
```

本机实测：**1 test OK，0.09 秒**。用假的 `openssl` 记录调用：首次为 req、req、x509；复用检查
为两次 checkend 且不重生成；强制续签时重新生成三份工件。每次子进程环境都不含模型/SMTP 变量
或合成标记，私钥保持 0600。

另做了一次原版浏览器手工 smoke：用入口打印的一次性配对链接完成配对，在原版登录页用上面绑定的
邮箱验证码登录，打开常用房间地址；原版时间线中已有伙伴的真实 runner 回复
（`TURN5-MX5RNRDK — confirmed, I received this task.`）。Host 自有账号运行时报告
“Unlock the system keyring”，入口把它作为诊断打印，`/selfhost-web` 房间界面仍可用。
证据：`task-ui-build/real-e2e/launcher-evidence/launcher-browser.json` 与
`launcher-room.png`。入口没有安装钥匙串替身，也没有启动测试邮件服务。

## 边界

- 项目、房间、伙伴和 runner 令牌由操作员 CLI 准备；本入口负责启动、配对、状态和停止，不在
  界面里创建项目和伙伴。
- 只验证原版 Web 界面在回环地址上的自托管使用；不是公网部署，不配置反向代理、TLS 公网证书或
  组织 SSO。
- Host 自有账号运行时的钥匙串提示保留；本入口不伪造钥匙串，也不把钥匙串缺失当作自建群聊
  失败的替代。
- 真实模型执行仍由已有的预览 runner 完成；本入口不改变队列、租约、授权或模型契约。
- Windows 的原生入口、完整安装包和跨机 runner 不在本次范围。
