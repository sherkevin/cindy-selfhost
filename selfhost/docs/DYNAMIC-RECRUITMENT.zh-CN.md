# 负责人按角色招募和管理伙伴

群里最初可以只有项目负责人。目标任务被领取后，负责人可从管理员给该项目登记的角色模板中选一至四个，发出一条点名派单。服务在同一 SQLite 事务中登记具名伙伴、加入本群、投递任务并完成负责人的当前任务。相同请求重试返回原回执。已有的伙伴保留原来的身份和角色设置。

**真实验收。** 在隔离 Linux 环境，原生 Codex 由真实模型选出实施工程师和审核员。模板主机主动领取工作、同时启动两个原生 Claude Code。两位伙伴分别点名负责人回报。群外主管派单后断开，在最后重连登记验收。首次实测 17.3 秒、5 个任务、6 条群消息，服务端实际观察到两个被招募角色同时运行。[原始测试回执](../tests/harness/dynamic-receipt.json)

另一次在两台机器上动态组队。Windows 审核员与 Linux 工程师同时执行并返工，18.7 秒完成首次验收。随后撤销 Windows 主机权限，由备用 Linux 主机接管同一审核员。备用机开启新的本机模型会话，从群历史找回线索。两阶段用时 30.1 秒，共完成 9 个任务。[跨机招募、撤销与恢复记录](../tests/harness/DYNAMIC-HOST-RECOVERY.zh-CN.md)

| 操作 | 执行者和边界 |
| --- | --- |
| 定义模板 | 管理员在服务机预先指定项目、角色名称、模板键、执行主机及 Claude/Codex 类型。当前能力上限固定为纯文本，模型地址和可执行文件仅在执行主机本地配置 |
| 加入、复用、派单 | 服务器校验执行器令牌、当前任务租约和该群登记的 Leader。伙伴按项目与模板复用；每次出站领取的短期凭据只限具体项目、该伙伴和一个群 |
| 移除角色 | 当前 Leader 可以从本群移除动态招募的角色。该群相关任务会取消、凭据失效。其他群的同名角色设置和会话受各自的授权控制 |
| 主机恢复 | 管理员可以把一个模板显式分配给同一项目已登记的备用主机。正常移交会撤掉旧凭据、使正在运行的旧租约失效，备用主机能重新领取。整台主机先被撤销时，其角色会从群移除、受影响任务取消；重新分配模板之后，由 Leader 在目标群重新邀请并派单 |
| 额度 | 主机和项目各有并发上限；同一角色同时最多占一个名额。另一群的工作仍需另取该群专属凭据。暂时无空位时返回空分配，主机稍后再取 |
| 上游复用 | 继续使用现有 Chat 的伙伴、成员、群消息和执行队列。模板登记、受租约约束的招募、主机出站领短期凭据是此自建扩展；公开上游已有个人伙伴 Profile 和按群/话题区分的会话设计。[上游群聊规则](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/docs/product-rules/bot-group-chat.md) |

## 服务和主机配置

在运行群聊服务的 Linux 机上，对现有项目设置额度并登记主机。主机凭据必须经管理员已有的私有通道交付，该凭据不会进入群聊、模型或 Leader 返回值。

```bash
python selfhost/chat/recruit_admin.py --db /private/chat.sqlite set-limit PROJECT_ID 2
python selfhost/chat/recruit_admin.py --db /private/chat.sqlite add-host PROJECT_ID worker-01 --slots 2 --token-file /private/new-host-token
python selfhost/chat/recruit_admin.py --db /private/chat.sqlite add-template PROJECT_ID engineering "Implementation engineer" HOST_ID claude
python selfhost/chat/recruit_admin.py --db /private/chat.sqlite add-template PROJECT_ID review "Review engineer" HOST_ID claude
```

在 Leader 的普通运行器配置中加入 `"recruit_keys":["engineering","review"]`。可选名单须同时经过服务端和本机管理员许可。启动独立模板主机：

```bash
python selfhost/runner/template_host.py --config /private/host.json --state /private/host-state --token-file /private/host-token
```

`host.json` 由执行主机管理员本地填写。每个模板文件采用现有文本运行器字段 `role`、`harness`、`binary`、`model`、`settings_file` 和 `instructions`。可用 `allowed_roles` 列出准许点名的角色名；每次只解析本群中唯一且已加入的对象。远端模板名称或 harness 与本地设置不一致会拒绝启动。

```json
{"base_url":"https://chat.example.test","max_workers":2,"templates":{"engineering":"/private/engineering.json","review":"/private/review.json"}}
```

## HTTP 及恢复

- Leader 使用已领取任务的凭据访问 `POST /selfhost/v1/runner/executions/{id}/recruit` 或 `/release-roles`，请求只包含 `operationId, executorId, epoch, templateKeys, text`。服务端在同一事务核对当前成员与授权。
- 主机使用自己的凭据访问 `POST /selfhost/v1/hosts/acquire`，提交 `operationId, workerId` 和可选的本地 `templateKeys`。有工作时领取最长 180 秒的单群凭据。主机对 `POST /selfhost/v1/hosts/slots/{id}` 提交 `workerId, action` 续期（`renew`）或结束（`release`）。服务器保存凭据摘要，回放同一领取请求不多占名额。
- 正常转移使用 `recruit_admin.py --db DB assign-host PROJECT TEMPLATE_KEY ALTERNATE_HOST_ID`。撤销使用 `revoke-host PROJECT HOST_ID` 或 `disable-template PROJECT TEMPLATE_KEY`。须事先在备用主机本地安装相应模板。主机间不自动搬迁 CLI 的私有会话记录，另一台机器会从自建群的当前话题记录重建上下文。网络超时的模型调用可能已经计费，服务端以租约期号阻止旧执行器重复发帖。

## 复跑

```bash
python -m unittest discover -s selfhost/chat -p test_recruitment.py -v
python selfhost/tests/harness/dynamic_e2e.py --dir /absolute/test-directory --claude /absolute/native/claude --codex /absolute/native/codex --settings /absolute/authorized-settings.json --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]'
```

真实验证会初始化隔离账号、角色、群、会话和 SQLite 数据，使用已授权模型完成纯文本任务。它不访问生产群。长任务恢复与外部工具写入的幂等性需要按实际工具分别验收。


## 操作员查看主机与移交（2026-12-02）

操作员使用现有 `recruit_admin.py` 的正常命令入口查看已登记主机、模板和当前占用，再决定是否把某个角色移交给明确批准的备用主机。所有命令都在项目数据库上本地执行；不探测网络，也不把数据库里的名额当成物理机器在线。

```sh
python selfhost/chat/recruit_admin.py --db DB list-hosts PROJECT
python selfhost/chat/recruit_admin.py --db DB show-host PROJECT HOST_ID
python selfhost/chat/recruit_admin.py --db DB list-templates PROJECT [--host HOST_ID]
python selfhost/chat/recruit_admin.py --db DB show-template PROJECT TEMPLATE_KEY
python selfhost/chat/recruit_admin.py --db DB check-handover PROJECT TEMPLATE_KEY STANDBY_HOST_ID --from-host PRIMARY_HOST_ID
python selfhost/chat/recruit_admin.py --db DB assign-host PROJECT TEMPLATE_KEY STANDBY_HOST_ID --from-host PRIMARY_HOST_ID --operation-id REQUEST_ID
python selfhost/chat/recruit_admin.py --db DB list-host-events PROJECT [--key TEMPLATE_KEY]
python selfhost/chat/recruit_admin.py --db DB revoke-host PROJECT HOST_ID
```

先用 `show-template` 核对 A 的绑定、角色、harness、群、在途任务和已占用的槽。用主机现有配置启动 B 的 `template_host.py`，它每次领取时上报本地模板键、角色、harness、并发上限与仍占用的槽。`list-hosts` / `show-host` 会显示项目登记的名额 `slots`、服务端有效租约数 `used`、本机最近上报的 `reportedMaxWorkers` / `reportedBusy`、报告时间 `lastSeen` 和实际可再承接的名额 `available`。只有 90 秒内的完整报告才有 `available`。服务端和本机仍在工作的同一槽只占一次，已退休但本机还在结束工作的槽继续占用本机容量。

| `check-handover` 结果 | 操作员动作 |
| --- | --- |
| `STANDBY_REPORT_MISSING` / `STANDBY_REPORT_STALE` | 保留 A 的槽，启动或恢复 B 的本地轮询，等有新报告再预检。 |
| `STANDBY_CAPABILITY_UNVERIFIED` | 比对 `reportedTemplates` 的键、角色和 harness。仅上报键的旧主机显示为 `legacy`；原任务仍可按既有协议执行，移交前先升级主机并等待一次完整报告。 |
| `HOST_AT_CAPACITY` / `PROJECT_AT_CAPACITY` | 等待名额释放。项目满额时，移交若能同时释放本模板在旧主机的有效槽，仍可使用这份容量。 |
| `HOST_NOT_IN_PROJECT` / `SOURCE_HOST_CHANGED` | 核对凭据和当前绑定，重新选择来源和目标。 |
| `ready: true` | 用相同 `--from-host` 和独立请求 ID 执行 `assign-host`。写入时在同一事务重新核对条件，拒绝时原运行和租约继续有效。 |

请求超时后用相同参数和 `--operation-id` 重试。已完成的请求会返回原回执并标记 `replayed: true`，即使后来换回 A、停用角色或重启，也只产生一次效果。相同 ID 用于其他目标或不同来源会返回 `OPERATION_CONFLICT`。旧版无 ID 的调用按目标推导固定 ID，已记录的旧移交事件也可识别。后来需要把同一模板再次交给同一目标时，请给新的显式 ID。使用新的操作重新启用后，通过既有招募流程恢复群成员资格。

`list-host-events` 可核对模板、来源、目标、请求 ID、执行该命令的本地操作系统用户及时间。历史事件可能没有用户或请求 ID。实际移交退休原槽，并让在途租约到期。备用端领取同一任务时会得到更高的租约期号，旧执行器不能再次结算。`disable-template` 与 `revoke-host` 继续独立生效。

在仓库根目录用 `python -m unittest discover -s selfhost/chat -p test_host_handover.py -v` 复跑合成验收。它覆盖报告缺失、报告过期、岗位或 harness 不符、容量、旧指令和并发重放、实际服务重启以及同项目的两群分别结算。[移交验收说明](../tests/host-handover-20261202.json)

这些检查使用 Linux 回环和独立合成项目。物理双机、真实模型、外部命令副作用的重试均需另外验收。
