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
