# 本地备份与整体验证恢复（中文指南）

这份工具为**已停止**的自托管预览 profile 创建一个可校验归档，并能把它恢复到一个新的私有目录。恢复后仍使用同一账号、群、伙伴、消息和已完成任务记录，但运行 PID、socket、锁、日志、本地凭据、项目 runner/manager 凭据、模型网关环境和活动租约不会从源 profile 复制。

命令已接入现有预览 CLI，不需要另装数据库工具：

```sh
python selfhost/deploy/preview-release.py stop \
  --data-dir /path/to/source-profile

python selfhost/deploy/preview-release.py backup \
  --data-dir /path/to/source-profile \
  --output /path/outside/source/backup.tar.gz

python selfhost/deploy/preview-release.py backup-verify \
  --archive /path/outside/source/backup.tar.gz

python selfhost/deploy/preview-release.py restore \
  --archive /path/outside/source/backup.tar.gz \
  --data-dir /path/to/new-private-profile

python selfhost/deploy/preview-release.py start \
  --data-dir /path/to/new-private-profile
```

`restore` 不会自动启动服务。恢复目录里的 `restore-audit.json` 记录归档 SHA-256、项目/账号/伙伴、计数、被排除/清理的状态、原授权元数据和重新签发结果；`backup-manifest.json` 保留原始清单。授权元数据只含 grant ID、角色、room/project 范围和到期时间，不含令牌或令牌哈希。

## 两个已发布入口

`preview-release.py start/stop/add-partner/backup/restore` 与
`original-web.py start/stop` 共用同一个 profile 数据库和端口。预览命令按固定顺序取得：

1. profile 根 `lifecycle.lock`（预览生命周期）；
2. `runner/partners/.add.lock`（伙伴配置）；
3. `original-web/lifecycle.lock`（原版网页入口）。

当前原版入口使用根 `lifecycle.lock`；启动和关联伙伴时再取伙伴 `.add.lock`。后备入口、备份和恢复还兼容历史原版入口的 `original-web/lifecycle.lock`。运行后备入口的项目先执行 `preview-release.py stop --data-dir <项目目录>`；运行原版网页的项目先执行 `original-web.py stop --profile <项目目录>`。两者共用数据库，备份会通过各自的运行记录判断源项目是否已停止。


恢复将 `config.json` 留至最后发布。两个入口都会检查 `.restore-in-progress.json`；意外中断后请用同一份归档和同一目标目录再次执行 `restore`。恢复会创建伙伴状态和日志所需的空私有目录；首次启动原版网页时重新生成证书并配对。 在共享磁盘首次加载原版网页时，启动器等待 Host 就绪最多 10 分钟。Host 提前退出会立即报告。


## 覆盖的状态

归档包含：

| 内容 | 说明 |
| --- | --- |
| `config.json` | 端口、区域、能力开关、项目/伙伴身份；源 profile 的绝对路径在归档中移除，恢复时按目标目录重建。 |
| `data/preview.sqlite` | 经 SQLite backup API 制作的一致副本，随后清理运行时/密钥/租约状态。 |
| `smoke.json` | 最近一次后端链路验收的群/消息 ID 和检查结果（不含令牌）。 |
| `runner/partners/partner-N/runner.json` | 伙伴的凭证引用配置（`model_env: true`）；旧式 `settings_file` 引用被移除。 |
| `runner/ui-real.json` | 界面用的无凭据元数据；恢复时改写到目标目录。 |

因此账号身份、群、文字消息、伙伴、已完成任务、项目/伙伴归属和会话历史主体会随数据库恢复。

## 明确排除或清理

| 排除/清理 | 原因 |
| --- | --- |
| `run.json`、`ui-code`、`lifecycle.lock`、`runner/partners/.add.lock`、`runner/hot-add.sock` | 运行进程、配对码和生命周期状态；恢复后不得复用。 |
| `account.json`、`runner/partners/manager.token`、`runner/partners/partner-N.token` | 本机账号和项目授权；恢复时只为仍有效且可映射的原授权签发新值，旧值失效。 |
| `runner/model-settings.json` | 不复制任何网关元数据/秘密；恢复时生成 `<model, model_env=inherit, env={}>` 无凭据文件。 |
| `runner/partners/partner-N/state/`、`logs/` | 原生会话/工作区和日志不进入归档，避免恢复活动执行状态。 |
| `runner_leases`、`runner_operations`、`work_claims` | 活动租约/领取/操作记录；恢复后不能直接对另一个 profile 生效。 |
| `group_work` 的 queued/running/stopping/needs_input | 改为 `cancelled`；已完成任务保留。 |
| 活动 discussion round、group plan、milestone stage | 结束/停止/暂停，避免恢复后自动继续。 |
| `message_deferrals`、`device_presence`、招募槽、主机凭据及实时能力报告、登录会话/验证码/限流/签名密钥 | 恢复后需重新建立的运行状态。岗位模板保留对已失效主机标识的引用。 |
| `runner_grants`/`control_grants` 的 token 哈希、本地 `credentials` | 全部清理；清单只保留仍有效授权的非敏感范围/到期元数据，恢复时按原范围重新签发。 |

SQLite 副本使用 `secure_delete` 和 `VACUUM`，减少已删除凭证/状态残留在空闲页的可能。

恢复招募岗位时，先用新标签登记主机，启动该主机并等它报告岗位、执行引擎和容量，再按《动态招募》用新的操作 ID 移交原模板。原有伙伴身份和移交历史保留。来自招募槽的授权需要在原群重新招募，旧备份中无法核实来源的 runner 授权也需要操作员重新确认。审计文件 `restore-audit.json` 会分别列出 `requires-recruitment` 和 `unverified-origin`。

## 恢复后的本机密钥与授权

备份会先清理 SQLite 副本，再从**同一份最终快照**读取归档字节、清单哈希和计数；清单中的 `files` 不会引用清理前的旧数据库。可用合成标记验证归档内部和恢复结果都不含源库里已清理的运行时数据。

恢复会：

1. 为项目 owner 账号生成**新的**本地 bootstrap 令牌，写入 `account.json`（`0600`）；旧账号令牌、登录会话和签名密钥失效；
2. 不为任何授权无条件新签固定天数。备份时按配置里的 token 文件与数据库 token 哈希做映射，只记录**仍然有效**且能映射的 manager/runner 授权（grant ID、角色、room/project 范围、原始到期时间）；
3. 恢复时只为这些有效授权生成新令牌，并保留原来的范围与**精确到期时间**（不会延长成新的 30 天）：
   - 项目级 manager/runner 仍是项目级；
   - room 级 runner 仍写回同一个 `room`，不会扩大成项目级；
   - 已撤销、已过期、无法映射、缺少 token 文件或旧格式没有授权元数据的，不签发新令牌；`restore-audit.json` 的 `reissued.reauthorizationRequired` 为 `true` 并列出原因。
4. 生成无凭据的 `runner/model-settings.json`；
5. 保持账号 actor ID、项目 ID、伙伴 ID、群和消息不变。

原版网页保留此前已确认的本账号伙伴关联。可核对 `restore-audit.json` 的 `sourceGrantId` 和 `newGrantId`。旧授权已撤销、过期或无法可靠映射的伙伴，恢复后不会启动执行器，原版伙伴页会提示待配置。保留可用的项目管理凭证时，操作者仍可登录查看群和历史消息。后备入口可用 `start --no-runner` 查看历史。

若审计要求重新授权，请先核对原来的角色、房间、期限与项目批准。需要重新批准时，`selfhost/chat/supervisor.py --db <目标数据库> grant <项目ID> <授权名> --role <批准的角色> --days <批准的天数> --token-file <目标manager.token>` 配置管理授权。房间执行器可使用 `selfhost/chat/runner_api.py --db <目标数据库> grant <项目ID> <伙伴ID> --room <房间ID> --days <批准的天数> --token-file <目标伙伴令牌文件>`。使用目标配置中的路径。退出并重新启动原版网页后可核对伙伴状态与新授权。

真实模型网关地址/令牌**不会**进入归档或恢复目录。恢复后第一次 `start` 仍按现有预览规则从父进程环境继承 `ANTHROPIC_BASE_URL` 和一个令牌变量；缺少时真实 runner 会 fail-closed。测试模式不需要网关环境。


## 目标目录、损坏归档与中断恢复

- 目标不存在：创建为 `0700`，写入 `.restore-in-progress.json` 后开始恢复。
- 目标存在且非空、没有匹配的中断标记：拒绝，不修改现有文件。
- 同一目的地使用根 `lifecycle.lock` 和 `original-web/lifecycle.lock` 串行化；第二个恢复或启动会等待锁；只有拿到锁后才检查标记，因此仍持有锁的写入者不会被误判为中断。第一个恢复成功后，等待者看到完整目标并拒绝，不会清空成品。
- 目标存在且有匹配归档 SHA-256 的 `.restore-in-progress.json`：只有在没有活动写入者（已取得目标锁）时才视为真正中断，清理本次半成品并从头重试。恢复进行中调用 `start` 会等待或在该目录标记未完成时拒绝启动；原版启动与关联命令也检查恢复标记。
- 归档缺失 manifest、格式版本不支持、gzip/tar 损坏、成员重复/越界、文件大小或 SHA-256 不符：在创建/修改目标前拒绝。
- 恢复成功后删除中断标记并写审计；失败或进程被终止时保留标记，重复同一命令即可安全续做。

## 权限与来源保护

- 归档权限 `0600`；恢复 profile、`data`、`logs`、`runner` 及伙伴目录为 `0700`；账号、配置、数据库、令牌、审计和清单为 `0600`。
- `backup` 在源 profile 的根 `lifecycle.lock`、伙伴 `.add.lock` 和 `original-web/lifecycle.lock` 内检查 `run.json`、`original-web/state.json`、读取配置/伙伴配置并制作 SQLite 一致副本；与预览 `start`、`stop`、`add-partner` 和原版入口的启动/停止共用兼容互斥机制。原版入口运行中时拒绝备份。
- 备份期间会对比配置文件、伙伴配置和数据库的 SHA-256；任何变化都拒绝并提示 `stop` 后重试。归档不能写进源 profile。

- 源 profile 只读：SQLite 使用只读连接 + backup API，配置/清单只读；测试对源目录逐文件 SHA-256 前后对比。
- 恢复/验证不会读取 `account.json`、令牌文件、模型网关环境或真实模型设置。

## 版本与审计

- 备份格式版本：`1`。
- 清单：`manifest.json`，含 `formatVersion`、`tool`、创建时间、账号/项目/伙伴元数据、文件 SHA-256/大小、排除项、清理项和 `grants`（仅仍有效授权的范围/到期元数据）。
- 恢复审计：`restore-audit.json`，含归档 SHA-256、恢复时间、计数、原授权元数据、逐项重新签发结果/原因和版本说明。
- SQLite 恢复后进行计数审计（账号、群、消息、已完成任务等）。

## 复跑

只使用操作者生成的合成临时 profile（`TMPDIR` 应放在 data3）：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-backup-e2e \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
python selfhost/tests/preview_backup_e2e.py -v
```

测试覆盖：完整备份→验证→恢复→启动→API/UI 读回；源目录不变；旧本地令牌 401、新令牌 200；真实模式 manager/runner 授权按原范围和到期时间重签；撤销/过期/旧格式不重签；room 授权不扩大为项目级；归档数据库与清单/计数来自清理后的最终快照（合成标记不在归档内）；损坏归档拒绝；非空目标拒绝；模拟标记恢复；两个恢复同目标一胜一拒且不清空成品；真实写入中 SIGKILL 后标记保留并续作；恢复未完成时 `start` 拒绝、续作后可启动；备份与运行中的 start 并发时等待后拒绝；备份与 add-partner 并发时归档内 config/database/partners 一致；原版入口运行/启动中拒绝预览备份、启动、停止，恢复后的原版页面通过正常配对+邮箱验证码读回同一群和消息；权限；审计字段。

原版页面读回测试只使用回环 SMTP 和占位模型端点，不调用真实模型：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-backup-e2e \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
CINDY_ORIGINAL_WEB_REPO=/path/to/original-web-integration \
python selfhost/tests/preview_backup_original_web.py -v
```

恢复后请用 `original-web.py pair --profile <恢复目录>` 取得新的配对链接，用原账号邮箱登录，打开原群并刷新即可查看消息。自托管网页会向自建服务核验当前账号。断网时出现连接提示，网络恢复后当前群会重新读取消息；配对过期时需重新配对，账号已退出时需重新登录。


## 限制

- 不包含 SeaweedFS/对象存储中的附件二进制；数据库里的附件元数据可能指向未恢复的外部对象。
- 不包含 runner 原生会话状态/工作区、日志、活动租约或运行进程；恢复后同一群的历史仍在，但原生长会话续聊不保证。
- 只支持一个本地 human owner 的预览 profile；其他本地账号凭据不会重新签发。
- 恢复保留源配置中的 Python、Node 和原生 Claude Code 绝对路径；换机器恢复时需要先按新机器路径调整 `config.json`。
- 只为仍有效且可映射的原授权签发新令牌；已撤销、已过期、缺少文件或旧格式归档需要操作员显式重新授权，恢复不会自动补发项目权限。
- 恢复不启动服务；端口沿用原配置，源服务必须已停止。
- 归档本身是操作者数据（含群消息），应由操作者放在私有目录并按需加密/备份；工具不会上传或联网。
