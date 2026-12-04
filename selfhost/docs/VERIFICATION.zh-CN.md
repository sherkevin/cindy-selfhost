# 首版验收记录

2026-11-30 的验收使用全新测试账号、临时数据库和回环连接。原版代码固定在 [v0.1.150](https://github.com/makecindy/cindy/releases/tag/v0.1.150)。新增服务的 Python 依赖固定为 aiohttp 3.14.5。

| 检查 | 结果与边界 |
| --- | --- |
| 源码获取 | 上游客户仓固定版本包含 24,285 个被 Git 跟踪的文件。独立公开协议仓在本仓保存 69 个文件，逐项对照原版内容与 Git 文件模式。 |
| 群聊和队列 | Linux 的独立虚拟环境通过 10 项 HTTP、WebSocket、持久化和队列测试。覆盖同一伙伴在两群的并发任务，同一群主线工作的顺序，跨账号和移除成员后的访问，工作者中断、租约过期接管、拒绝旧结果、结算去重，以及交接总量限制。 |
| 端点配置 | 4 项生成器回归测试通过。上游原版解析器接受测试中的两区回环开发配置和两区 HTTPS 配置，拒绝生产模式 HTTP。配置中统计到 51 条地址引用和 41 个主机名；配置清单与运行时出站流量需分别验收。 |
| 手机协议 | 两份未改动的原版移动端 TypeScript 模块实际运行。10 个 HTTPS 请求全部返回 200，真实 WSS 收到对应新消息。运行于 Node，展示层依赖由测试替身提供。[复现步骤、哈希与样例](../tests/UPSTREAM-MOBILE.zh-CN.md) |
| 待验部分 | 原生 Windows、Android 和 Web 登录操作，使用自建身份的两种中转，真实 Codex / Claude Code 跨机长任务及其原生会话续接，完整断网策略和端到端去云。 |

Linux 本机回归结果摘要：

```text
python -m unittest discover -s selfhost/chat -v
Ran 10 tests in 3.667s
OK

python -m unittest discover -s selfhost/tools -q
Ran 4 tests in 0.615s
OK
```

## 2026-12-01 后端集成回归

从已发布 alpha.6（`dec588ad`）继续，吸收历史 alpha.7 候选的三项实际功能差异：可选邮箱注册确认与旧库迁移、交付文件必含/禁止内容检查、过期租约再领取的阶段计时。新注册接口按照固定 v0.1.150 原版 SDK 请求形态实现，默认仍关闭公共注册。新增真实 HTTP 正反例涵盖确认前无会话、设备绑定、票据不可重复消费、账号隔离、刷新和退出；新增独立审核拒绝含禁用内容的文件、阶段不错误推进，以及过期重领计时测试。

使用 Linux Python 3.12.16、aiohttp 3.14.5、PyJWT 2.15.1，在独立临时数据库和回环端口执行 12 个后端测试模块：**62 项全部通过，0 失败、0 跳过**。以各模块真实退出码及终态统计为准。测试涵盖已有鉴权、群聊、附件记录、独立群外控制、动态招募、文件交付、扫码及工作队列回归。

[机器可读验收结果](../tests/backend-integration-20261201.json)。复跑：安装固定 `selfhost/chat/requirements.txt`，在 `selfhost/chat` 下执行 `python -m unittest discover -s . -v`；本轮实际逐模块 `python -m unittest -v MODULE`，各使用独立临时目录，最多四个测试模块并发。此验收仅证明后端切片，未验原生图形客户端、公网部署、真实模型行为或完整 80 项产品对标；不升级已有综合功能矩阵状态。

## 2026-12-01 群资料与可恢复归档

新增原生群设置 PATCH 形态、修改群名/主题/描述、邀请策略（可选服务启用时）、归档与恢复。验证所有者/管理员授权与外部账号拒绝、版本冲突、重复提交、数据库重开、保留历史、取消本群待执行与在途任务、拒绝迟到回写、其他群不受影响、阶段暂停/显式恢复和招募槽撤销。归档期间禁止新消息、表情、附件写入和邀请，未宣称支持 all/sequential 调度、解散或完整成员管理。

专项 5/5，联合回归 **13 模块 / 67 项全部通过，0 失败、0 跳过**。测试使用隔离身份及本机 HTTP/SQLite，包含 cryptography 50.0.2 的可选邀请服务。原生界面尚未实测，不升级 80 项综合验收表。[机器可读验收结果](../tests/group-management-20261201.json)。复跑：安装 requirements.txt 与 requirements-invitations.txt，在 selfhost/chat 运行 `python -m unittest discover -s . -v`；实际逐模块并发 4 路，独立临时目录。

## 2026-12-01 群成员管理与退出

按固定上游成员管理请求，实现群成员邀请自己的伙伴、管理员与群主角色管理、普通群真人群主转让、成员离群时自动移出本群伙伴及撤销本群工作、原邀请链接失效。项目群保留单独的批准伙伴、项目所有者和 Leader 边界；项目所有权迁移、封禁/解散及图形界面仍待验。专项 4/4，联合回归 **14 模块 / 71 项通过，0 失败、0 跳过**；原版移动客户端源码按原 Git blob 构建并执行 HTTPS/WSS 兼容回归，14 次 HTTP 均为 200，真实消息/表情事件通过。后者为现有客户端协议兼容复验，不代表此次新群管理功能已通过原生 UI。

[机器可读验收结果](../tests/group-members-20261201.json)。按 `selfhost/chat` 的现有 unittest 命令与 `selfhost/tests/upstream_mobile.py --upstream <固定源码 checkout>` 复跑。

## 2026-12-01 原版移动客户端群聊协议闭环

固定已发布后端 f052d862，原版客户端和订阅源码两条独立真实网络操作链均通过（47 / 89 次 HTTP 请求）。C01/C02/C03/C06 按原矩阵验收条件通过，详见 [原版移动群聊协议验收](../tests/NATIVE-CHAT-PROTOCOL.zh-CN.md)。仅协议及测试 worker 验收，原生界面、真实模型执行及其他能力不扩大认定。

## 2026-12-01 群解散及个人列表状态

实现固定原版群生命周期合同：仅群主可不可逆解散，停止本群任务、阶段和招募槽、撤销邀请并保留原授权历史；独立账号列表移除支持同账号跨端同步及离群后使用，不删除历史或改变他人权限。旧数据库成员历史迁移只用于列表状态，不能恢复群读取授权。专项 5/5，**15 个后端模块 / 76 项全部通过，0 失败、0 跳过**。原版移动客户端 lifecycle、sync、members 三条真实 HTTPS/WSS 操作链全部通过，共 196 次 HTTP 请求（含预期权限拒绝）。首次生命周期脚本误用 Desktop archive action，修正为原版移动 update action 后通过；失败原始日志保留。此批仅后端与原版协议验收，未验图形界面、真实模型或生产部署；原 80 行矩阵状态保持不变。

[机器可读验收结果](../tests/group-lifecycle-20261201.json)。复跑：安装固定 requirements.txt 与 requirements-invitations.txt；在 selfhost/chat 运行 `python -m unittest discover -s . -v`，在仓库根运行 `selfhost/tests/upstream_sync.py --upstream <固定上游源码> --scenario lifecycle`（另有 sync、members 两场景），各使用独立临时目录。

## 2026-12-01 双账号认证隔离（A02）

当前发布基线 84ee8c08，原认证 SDK 双账号测试、原单账号 SDK 流程和 7 项后端鉴权回归通过。双账号测试 52 次真实 HTTPS 请求、两次真实回环 SMTP 投递，确认刷新撤权和群数据隔离。A02 按原协议验收标准升级为已验；未宣称真机或生产账户验收。C08 仅修复矩阵证据文件索引格式。详见 [认证验收](../tests/UPSTREAM-AUTH.zh-CN.md)。

## 2026-12-01 群封禁及私聊回归

按固定原版桌面群管理成员操作实现持久化 ban/unban。封禁真人同时退出本群伙伴、取消本群任务、撤销其邀请链接；新旧邀请均不得使被封禁者复入；被封禁账号即使使用自己伙伴身份也无法读取邀请摘要。伙伴独立封禁不影响其真人主人或其他群。解除封禁只移除限制，不恢复成员权限或已取消工作。实际 HTTP/SQLite 专项 4/4，完整后端 **16 模块 / 80 项通过，0 失败、0 跳过**。原版移动端 lifecycle、sync、members 三场景 196 次 HTTP 请求通过，原版移动及桌面私聊交付、历史镜像和搜索场景另行通过。修复 Linux 测试构建的四个上游公开包导出映射，不修改上游源码。私聊使用合成主会话，原生 UI、真实设备云伙伴迁移和实际模型不在本轮验收。矩阵 9 已验 / 12 局部 / 59 未验，未提高原有判据。

[机器可读验收结果](../tests/group-bans-20261201.json)。复跑：安装 requirements.txt 与 requirements-invitations.txt，在 selfhost/chat 执行 `python -m unittest -v test_group_bans`；原版私聊在仓库根执行 `python selfhost/tests/upstream_mobile.py --upstream <固定上游源码> --direct`。

## 2026-12-01 C05 双账号图片与文件

官方 SeaweedFS 4.56 实体进程及隔离 HTTPS/S3/SQLite，原版移动客户端方法完整走通两独立合成账号、两群、文本与有效 PNG 上传下载、移除成员后新旧下载授权失效、跨群隔离、封存版本保护及真实清理。20 次群 HTTP 请求，预期状态 15×200、4×403、1×404。C05 按原验收判据升级为已验，矩阵 **10 已验 / 11 局部 / 59 未验**。本批仅增加测试和验收文档，产品后端与上一已通过 16 模块/80 项回归的版本相同；未宣称原生 UI、缓存或生产验收。[完整验收说明](../chat/MEDIA.zh-CN.md) · [结构化实测结果](../tests/media-accounts-20261201.json)。

## 2026-12-01 独立进程私聊续聊

原版私聊操作链由两个独立客户端进程完成，服务重建一次，40 次实际 HTTPS 请求，四条私聊消息、独立群的一条消息、两次执行、重复镜像无重复记录，其他账号读取和搜索被拒。证据见 [私聊续聊](../chat/DIRECT.zh-CN.md) 与 [机器可读报告](../tests/direct-continuation-20261201.json)。本次仅验收脚本、证据及文档变更，产品源码未变；此前 16 模块/80 项联合回归仍为原发布基线证据，不宣称本轮重跑。C09 保持局部，设备归属迁移、原生界面与真实模型另验。

## 2026-12-01 伙伴主力电脑归属（C09 前置）

按固定 v0.1.150 客户端的三处真实调用实现 `PATCH /v1/actors/{id}`：`homes.ts` 的首次登记、`runtime.ts` 的迁移与带 `disabled` 的收回、移动端 `setHome` 读取的 `homeDeviceId` 与 `error.details`。归属以比较并设置方式保存，期望值与当前值不同即返回 `409 HOME_DEVICE_CONFLICT`，并在 `error.details.homeDeviceId` 里给出赢家；收回走同一条比较，已收回伙伴用自身身份写入返回 `403 ACTOR_DISABLED`。`actors` 就地增加 `home_device` 与 `disabled` 两列，旧库启动时补列。

专项 10/10，完整后端 **17 模块 / 90 项全部通过，0 失败、0 跳过**（Python 3.12.16、aiohttp 3.14.5、PyJWT 2.15.1、cryptography 50.0.2，独立临时库与回环 HTTP）。服务端核对的是账号对伙伴的归属，未把 `homeDeviceId` 与该账号的真实设备身份绑定，也未运行原版 `registerCompanionHomes` 端到端场景；`companionHome` 继续默认关闭，资料快照与能力配置迁移、定时任务在主力电脑执行均未实现，矩阵维持 **10 已验 / 11 局部 / 59 未验**。[功能说明](../chat/COMPANION-HOME.zh-CN.md) · [机器可读结果](../tests/companion-home-20261201.json)

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_companion_home`。

## 2026-12-01 群内伙伴授权与撤权（C10 局部）

按固定 v0.1.150 原版移动端的 `manageGroup` 与成员视图实现每群独立的伙伴授权：`POST /v1/conversations/{id}/bot-access` 以调用方看到的 `expectedRevision` 写入 `none`/`chat`/`tools`，成员视图带 `guestAccess` 与 `accessRevision`，执行记录带 `access_mode` 与 `access_revision`。撤权在同一事务内取消该伙伴在本群的排队与在途执行；重试点名照常发消息但不产生执行；非主人、非本群伙伴和真人 actor 均被拒。

专项 6/6；完整后端 **18 模块 / 96 项全部通过，0 失败、0 跳过**。原版客户端场景使用未修改的 v0.1.150 移动端模块，真实 HTTPS 与 SQLite，21 次实际请求：默认 `chat`、改为 `tools`、旧版本冲突被 `409 REVISION_CONFLICT` 拒绝、撤权后在途执行被取消且迟到回写 `409`、重试点名不产生执行。C10 由「未验」改为「局部」，矩阵 **10 已验 / 12 局部 / 58 未验**；同一行的个人代答（`/conversations/{id}/mask`、`mentions`）尚未实现，成员名片也只有现有名字与头像。[功能说明](../chat/GROUP-ACCESS.zh-CN.md) · [机器可读结果](../tests/bot-access-20261201.json)

边界：`chat` 与 `tools` 目前只是存储与如实上报的标签，执行端只做文字回复，没有任何工具可被这一档拦下；不宣称工具权限已生效。原生界面、device-link 配对与真实模型未验。

复跑：安装 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_bot_access`；原版场景在仓库根执行 `python selfhost/tests/upstream_bot_access.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild>`。

## 2026-12-01 个人 AI 代答与提及收件箱（C10 进一步）

本人把一个自己的伙伴绑到某个群；群里有人点名这个人时，伙伴替他回答。消息作者是伙伴并带 `maskAttribution`（本人 + 伙伴），伙伴不进成员列表，代答执行以本人身份运行（`access_mode: owner`、`mask_owner_id`）。设置按群、按人保存并带版本：`GET/POST /v1/conversations/{id}/mask` 的 `save` 用 `expectedRevision` 比较并设置，`resume`/`stop`/`participate` 只改变是否代答。定时与手动档下本人亲自发言即接回，同一事务取消排队与在途代答；始终档不自动接回。提及收件箱 `GET /v1/conversations/{id}/mentions` 支持未读与全部两种范围、`before` 游标与 `hasMore`，把问题和代答配对；`POST …/mentions/read` 只确认本人被点名的消息，且不推进普通已读位置；广播不算点名。

专项 11/11；完整后端 **19 模块 / 107 项全部通过，0 失败、0 跳过**。原版 v0.1.150 未修改的移动端模块走真实 HTTPS 与 SQLite，24 次实际请求：读出未绑定状态、绑定后状态 `enabled`、代答执行带本人归属、伙伴回写带归属、客户端读到收件箱并与代答配对、确认后未读清空而历史仍在、本人亲自发言后状态 `paused` 且再被点名领取为空、群历史中伙伴仅一条消息。矩阵维持 **10 已验 / 12 局部 / 58 未验**：C10 的剩余缺口是成员名片，以及该版本把代答设置界面与会话动作编译关闭（`BOT_GROUP_PERSONAL_REPLIES_ENABLED = false`），因此绑定与动作按文档路由驱动、由客户端验证收件箱、状态与本人发言路径。[功能说明](../chat/PERSONAL-MASK.zh-CN.md) · [机器可读结果](../tests/personal-mask-20261201.json)

边界：私人汇总未实现，`digest` 动作明确返回 `400 UNSUPPORTED_CAPABILITY`，`digestStatus` 保持 `idle`；本服务没有设备在线状态，状态不会报告 `offline`；`chat`/`tools` 两档仍只是如实上报的标签。原生界面、device-link 配对与真实模型未验。

复跑：在 `selfhost/chat` 执行 `python -m unittest -v test_personal_mask`；原版场景在仓库根执行 `python selfhost/tests/upstream_mention_inbox.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild>`。

## 2026-12-02 群内成员名片（C10 最后一块）

按固定 v0.1.150 客户端 `ChatGroupSettingsAction` 的 `nickname` 与 `avatar` 两个动作实现同一个路由 `POST /v1/conversations/{id}/nickname`：`{operationId, actorId, nickname}` 写群昵称，`{operationId, actorId, avatar}` 写本群头像，未发送的字段保持不变，`null` 或全空白恢复账号身份。只有本人、或本人名下伙伴的主人能写，目标必须是本群已加入成员；私聊、已归档与已解散的群拒绝写入。成员列表与快照返回 `name`（群昵称优先）、`displayName`（账号名）、`nickname`、`avatar`、`groupAvatar` 与恒为 `null` 的 `defaultAvatarUrl`；个人部署按固定客户端「个人视角不下发部门」的规则不返回组织与部门字段。消息体保留发送时的账号名，客户端按当前成员解析显示名，因此改名不改写历史、不改归属。`/me` 新增 `groupMemberAvatar: 1`。

专项 7/7；完整后端 **20 模块 / 114 项全部通过，0 失败、0 跳过**。原版 v0.1.150 未修改的移动端模块走真实 HTTPS 与 SQLite，17 次实际请求：读能力位、本人用客户端自己的 `manageGroup` 写群昵称（前后空白被去掉）、客户端 `chatGroupView` 渲染出群昵称而 `displayName` 仍是账号名、改名前的消息保存名不变而显示名随成员解析变化、群头像覆盖账号头像且只在本群、客户端自己的 `avatar: null` 恢复账号头像、他人写入被 `403 ACTOR_NOT_OWNED` 拒绝、清空昵称回到账号名。矩阵维持 **10 已验 / 12 局部 / 58 未验**：C10 的三部分（群内授权、个人代答、成员名片）都已落地，但该行验收包含原生设置界面，且本服务不提供账号公共资源上传与企业通讯录。[功能说明](../chat/MEMBER-CARD.zh-CN.md) · [机器可读结果](../tests/member-card-20261201.json)

边界：原生「我在本群的资料」页面未点过；换头像依赖账号的公共资源上传服务，不在聊天服务内，因此群头像的写入走文档路由，读取、改昵称与恢复头像走原版客户端代码；本服务没有组织维度，不下发企业实名、部门与外部标识。原生界面、device-link 配对与真实模型未验。

复跑：在 `selfhost/chat` 执行 `python -m unittest -v test_member_cards`；原版场景在仓库根执行 `python selfhost/tests/upstream_member_card.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild>`。

## 2026-12-02 伙伴主力电脑绑定真实设备身份（B04/C09 前置）

`GET /v1/me` 现在返回 `deviceId`——这次登录所用设备，取自登录会话本身——并以布尔 `true` 下发 `companionHome`，与原版桌面端 `chatServer.ts:1345-1346` 的判据一致（`capabilities.companionHome === true && !!deviceId`）。首次登记（`expectedHomeDeviceId: null`）是电脑认领自己运行的伙伴，只能报出这次登录的设备，报别的电脑返回 `403 HOME_DEVICE_MISMATCH` 且不写入；主动迁移仍带当前值、可以换成另一台，让出（`homeDeviceId: null`）不受限制。`init-user` 生成的账号密钥没有登录会话，`/me.deviceId` 为 `null`，客户端据此关闭该功能，用这种密钥做首次登记保持旧的不核对行为。

专项 15/15（原 10 项 + 设备身份 5 项）；完整后端 **20 模块 / 119 项全部通过，0 失败、0 跳过**。原版 v0.1.150 未修改的桌面端 `apps/desktop/src/main/companion-cloud/homes.ts`（连同 `types.ts` 与 `shared/companionCloud.ts`）走真实 HTTPS 与 SQLite，28 次实际请求：两台登录设备各自从 `/me` 读到自己的设备与能力位；先到的电脑用 `registerCompanionHomes` 认领空的主力电脑并跳过已收回、被本机降级的伙伴；后到的电脑拿旧列表竞争失败，按 `409` 的 `error.details.homeDeviceId` 更新本地，服务端只留一个赢家；已有主力电脑的伙伴在下一轮不发请求；迁移按当前值换到另一台；首次登记报别的电脑被拒；让出后下一台能重新认领。矩阵维持 **10 已验 / 12 局部 / 58 未验**：B04 的验收是「用户退出后定时任务与协同继续推进、桌面执行并回报」，本次只补上「哪台电脑运行」的真实设备来源，定时继续、桌面执行与资料快照/能力配置迁移都未实现；C09 的跨设备续聊此前已验，本次不改变其判据。[功能说明](../chat/COMPANION-HOME.zh-CN.md) · [机器可读结果](../tests/companion-home-20261202.json)

边界：设备身份来自登录会话，服务端仍无法证明这个字符串对应某台物理机器，可信配对（device-link）不在本服务内；原生图形界面未驱动；真实模型未验。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_companion_home`；原版场景在仓库根执行 `python selfhost/tests/upstream_companion_home.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild>`。

## 2026-12-02 凭据保存与账号恢复（A05 局部）

登录会话存在数据库里而非进程里：访问令牌摘要、过期时间、刷新凭据和所属设备在服务重启后仍然有效；待用的邮箱验证码按进程内密钥生成，重启即作废。原版 `@cindy/auth-client` v0.1.150 连着两个真实服务进程、同一个 SQLite 库跑完 17 次请求，验证码只经回环 SMTP 接收端传递：登录后 `/api/me` 与聊天 `/v1/me` 是同一个 actor；**停止并重新启动服务进程**后，原访问令牌在两个接口上继续可用，不需要新验证码；`refresh` 为同一成员轮换出新令牌对并让旧刷新凭据失效；`logout` 让该次登录的 `/api/me`、`/v1/me` 与 `refresh` 全部返回 `401`；按服务真实限制等待一分钟后重新验证同一邮箱，成员与聊天 actor 仍是原账号，没有新建账号。

A05 由「未验」升为「局部」，矩阵 **10 已验 / 13 局部 / 57 未验**。本轮没有产品代码变更，完整后端 **20 模块 / 119 项**在同一棵树上重跑通过，0 失败、0 跳过。[功能说明](../chat/AUTH.md) · [机器可读结果](../tests/credential-recovery-20261202.json)

边界：客户端把凭据放进操作系统钥匙串，本服务不运行钥匙串，也不点原生登录界面；丢失邮箱后的账号恢复（备用地址、恢复密钥、人工申诉）未实现；组织 SSO 与账号切换未实现。

复跑：安装 `requirements.txt` 与 `aiosmtpd==1.4.6`，在仓库根执行 `python selfhost/tests/upstream_credential_recovery.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild> --zod <zod@4.3.6>`。

## 2026-12-02 群聊执行停止（S03 中止部分 / C07 局部）

固定 v0.1.150 的桌面端与移动端都用 `POST /v1/conversations/{id}/executions/{work}/control?runEpoch=N`、正文 `{operationId, action:"stop"}` 停止某个伙伴当前这一轮。`runEpoch` 是调用方看到的那一轮：排队中的执行是 `epoch + 1`，正在执行的是 `epoch`（客户端用 `botGroupStopRunEpoch` 计算）；拿已被接管前的旧编号来停会得到 `409 RUN_EPOCH_CONFLICT`，并在 `error.details.runEpoch` 给出当前编号，新的一轮不受影响。

只有伙伴的主人能停，群主/管理员角色不能停别人的伙伴，用伙伴自己的 `X-Chat-Actor` 调用也会被拒。排队中的执行直接变 `cancelled`，不再被领取；正在执行的先变 `stopping`：下一次心跳返回 `{"stopping": true}` 且不再续租，完成回写被 `409 EXECUTION_STOPPING` 拒绝，所以停掉的这一轮不会把半成品答案发进群；执行端 `cancel`/`fail` 立即结算为 `cancelled`，失联则租约到期（最多 90 秒）后由下次读取或领取结算。`stopping` 仍占着话题位次，不会让后一单插队；归档、解散、撤权与代答收回也会一并取消它。

专项 7/7；完整后端 **21 模块 / 126 项全部通过，0 失败、0 跳过**。原版 v0.1.150 未修改的移动端 `chatServerClient.ts` 走它自己的 `stop()`，真实 HTTPS 与 SQLite，23 次实际请求：排队中的执行被客户端按 `runEpoch=1`（0+1）停为 `cancelled`；领取后的在途执行按 `runEpoch=1` 停为 `stopping`；执行端心跳得到停止信号，完成被 `409 EXECUTION_STOPPING` 拒绝，`cancel` 后结算；群里只有两条点名消息，没有答案。矩阵维持 **10 已验 / 13 局部 / 57 未验**：S03 的验收是本地任务运行时的「暂停、插话、恢复和停止」，固定聊天客户端只有 `stop` 这一个执行动作，暂停/插话/恢复属于桌面端本地运行时，因此 S03 仍记未验；C07 的群内停止路径补上了，但计划、返工、审核与验收仍未实现。[功能说明](../chat/STOP-CONTROL.zh-CN.md) · [机器可读结果](../tests/stop-control-20261202.json)

边界：没有计划接口，桌面端「停止全部」里先停计划那一步在本服务里没有对象；「群里的 Cindy」不存在，取消等待助手电脑的路径无对应场景；原生停止按钮、device-link 与真实模型未验。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_work_control`；原版场景在仓库根执行 `python selfhost/tests/upstream_stop_control.py --upstream <v0.1.150 源码> --node <node> --esbuild <esbuild>`。

## 2026-12-02 群计划（C07 局部补全）

固定 v0.1.150 的桌面端与移动端都不会自己创建计划，但都会读取计划、渲染请求消息上的 `cindy.plan` 卡片，并用自己的 `actPlan` 发起 `start/stop/dismiss/continue/retry/skip/remove/reassign`。本轮按客户端实际字段实现：`POST /v1/conversations/{id}/plans` 在一条已有请求消息上建立工作型计划，正文为 `{sourceMessageId, organizerId, request, steps:[{botId, task}]}`，1–6 步；`GET /plans` 返回开放计划优先的最近 50 条，`?ids=` 按编号读回已关闭计划；`POST /plans/{planId}` 的每个动作都必须带 `expectedRevision`，旧版本返回 `409 REVISION_CONFLICT` 并在 `error.details.revision` 给出当前值。

计划不是另一套执行系统：开始一步只是入队一条普通执行，带 `plan_id` 与 `plan_step`，领取、90 秒租约、心跳与停止规则原样复用。某步完成后记录结果消息，计划转 `waiting`，最后一步完成转 `done`；失败或取消转 `waiting`，`retry` 复用该步原有执行行并把 `epoch` 加一，`reassign` 后由新伙伴执行。只有创建者能 `stop` 计划（它会停掉别人伙伴的当前一轮，群主/管理员身份不够）；其他动作允许创建者或群主/管理员。移除步骤、重派伙伴会同步刷新卡片 fallback；移出执行步骤的伙伴或撤掉其本群权限会让该步失败并回到等待。归档与解散把本群所有开放计划关为 `stopped`，之后执行端再回写也不会重开。

开发中自身错误五处：测试把重放用的固定操作 ID 用在已有计划的源消息上，先撞 `409 PLAN_EXISTS`（改用新源消息并分别验证重放与重复创建）；`expectedRevision` 缺省时误传 `expected:null` 而不是省略字段（改为最小正文并期望 400）；连续重派用了动作前的旧修订（改为每次动作后重取计划）；重派后执行行仍属于旧伙伴，新伙伴领取不到（在重试路径同时把执行的 `bot` 改成步骤当前伙伴）；`room_closed` 在遍历游标上直接更新（改为先 `fetchall()`）。另补两处防护：非复用的 `_begin` 若同一步已有执行行则拒绝，避免唯一键冲突变成 500；创建时的事件带上 `proposed` 状态而不是空值。原生场景还有两处测试自身错误：打包时未启用展示层替身，`chatGroupView` 调到被禁用的翻译函数；完成首步后仍拿旧页面对象断言消息数（改为重新加载并重建视图）。

专项 10/10；完整后端 **22 模块 / 136 项全部通过，0 失败、0 跳过**（658.5 秒）。原版 v0.1.150 未修改的移动端 `chatServerClient.ts` 走它自己的 `load`、`actPlan`、`stop`，真实 HTTPS 与 SQLite，75 次实际请求，其中计划读取 12 次、创建与动作 10 次：请求消息出现 `kind:"plan"` 卡片且 `planId` 与计划一致；`start` 后执行带正确的 `plan_id/plan_step` 并可领取，完成后计划 `waiting` 且答案落群；`continue` 由第二位伙伴完成，计划 `done` 且不再出现在开放计划中；`remove`、`reassign`、`dismiss` 生效并刷新卡片；客户端的 `stop(room,'stop-all')` 先停计划再停执行，计划 `stopped`、执行 `stopping`，执行端 `cancel` 后结算；`?ids=` 仍能读回已停止计划。矩阵维持 **10 已验 / 13 局部 / 57 未验**：C07 的计划、顺序分工、失败重试与停止已有，但验收还要求真实双引擎并行、返工、审核与人工验收。[功能说明](../chat/PLANS.zh-CN.md) · [机器可读结果](../tests/plans-20261202.json)

边界：没有 talk 计划与 `skip`（本服务不提供轮流发言的群能力，固定客户端也不会为工作型计划发跳过）；没有计划评论消息、带模型的规划器、桌面端 `deferExecution` 计划保留；执行端是合成执行器，不验证模型质量、双引擎并行、返工与人工验收；原生计划窗口没有点过。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_plans`；原版场景在仓库根执行 `python selfhost/tests/upstream_plans.py --upstream <v0.1.150 源码> --workspace <data3 可写目录> --node <node> --esbuild <esbuild>`。

## 2026-12-02 安排前的暂存与一张未结束安排（C07 局部补全）

固定 v0.1.150 桌面端发「安排分工」请求时，先以 `deferExecution: true` 发消息，再让本机规划器决定是否建卡（`chatServer.ts:5233`）；规划器不建卡、失败或请求无法安排时，客户端用 `POST /conversations/{id}/messages/{id}/continue` 让这条请求按普通消息回答（`2908`、`2913`、`2930`、`5559`）。本服务此前原样拒绝这个字段，桌面端的分工请求发不出去。本轮补上这条闭环：暂存消息照常入库与显示，但不唤醒任何伙伴；建计划会消费暂存；`continue` 只放开一次，重复调用不会产生第二轮执行；普通消息 `409 NOT_DEFERRED`，直聊 `400 UNSUPPORTED_CAPABILITY`，他人放开 `403 ROLE_REQUIRED`。

同时按产品规则补上两处：一个群同时只有一张未结束的安排（`proposed`/`running`/`waiting`），自己未开始的卡可被新请求替换为 `superseded`，其余情况 `409 PLAN_OPEN`；暂存不是永久挂起——固定版本里 `deferExecution` 只是推迟两分钟，所以超过两分钟的暂存由下一条到达服务端的请求按普通消息放开，规划器崩溃或用户中途放弃不会把消息永久搁置。桌面端只有在服务端声明 `groupDiscussionParity` 时才会调用 `cancel-planning`（`chatServer.ts:656`），本服务不声明该能力，这条路径明确未实现。

开发中自身错误两处：最初把暂存实现成永久挂起并写进了文档，重读固定产品规则 `bot-group-chat.md` 第 564、568、1299 行后发现服务端只是推迟两分钟，改为超时回退并补测试；原有的移除/重派测试在结尾创建单步计划，新「一张未结束安排」规则会把正测试的计划顶成 `superseded`，改为先 `stop` 再建单步计划。

专项 14/14；完整后端 **22 模块 / 140 项全部通过，0 失败、0 跳过**。本轮没有重跑原生客户端场景：移动端客户端不发送 `deferExecution` 也不创建计划，这条路径只存在于桌面端主进程，而驱动桌面端需要它的界面与规划器；证据是固定客户端源码契约加后端真实 HTTP/SQLite 测试。矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 的真实双引擎并行、返工、审核与人工验收仍未做。[功能说明](../chat/PLANS.zh-CN.md) · [机器可读结果](../tests/planning-hold-20261202.json)

边界：桌面端本身未驱动，`cancel-planning`/`groupDiscussionParity` 未实现，规划器与原生计划窗口未跑；talk 计划、`skip`、计划评论消息仍没有；执行端是合成执行器，不验证模型质量。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_plans`。

## 2026-12-02 计划补充话：运行中续做同一步，等待时返工（C07 局部补全）

固定 v0.1.150 桌面端在计划 `running`/`waiting` 时，把不带点名的补充话发到 `POST /conversations/{id}/plans/{planId}/messages`（`chatServer.ts:5204` 的 `commentPlan` 与 `5230` 的路由），并读取计划视图的 `note_message_ids` 把补充内容放进当前步骤的上下文（`145` 字段、`4223` 的 `userNotes`、`3946` 的按 ID 补齐）。本服务此前对该路由返回 404。本轮按产品规则 §7.4（`bot-group-chat.md:634-635`）实现这条闭环：运行中补充在本步当前回合结束后交给同一位伙伴继续，等待中补充让刚做完的伙伴返工。

补充消息照常入库、显示、计未读并接管本人代答，但静默处理——不唤醒其他伙伴、不产生普通执行或代答；计划视图按时间顺序返回 `note_message_ids`。补充只能加在 `running`/`waiting` 的计划上，创建者或群主/管理员可加；`proposed` 与已关闭计划返回 `409 PLAN_CLOSED`，他人 `403 ROLE_REQUIRED`，`deferExecution: true` 返回 `400 INVALID_PARAMS`。运行中：若该步执行已领取（`running`/`stopping`），回合完成后保留本轮答案，复用同一条执行行（`epoch` 加一）让同一步再跑一轮，这一轮读得到补充后才转 `waiting`/`done`；若执行仍在排队，补充会自然进入这一轮的上下文，不额外重跑。等待中：补充立即让当前步返工——同一条执行行重新入队、修订递增并发出 `plan.changed`，完成后仍转 `waiting`，用户再决定继续或停止。

开发中自身错误一处：给备注表建索引时写成 `(plan,rowid)`，SQLite 不接受在索引里直接引用 `rowid`，改为 `(plan,created)`，读取按 `created,rowid` 排序。另有一处设计修正：最初打算只要计划在运行就把补充记为「回合中」，随后按真实领取状态区分——补充到达时执行仍在 `queued`，说明这一轮还没读取上下文，回合完成后不应白跑第二遍；补了专项测试锁定这个边界。本轮没有测试失败，专项 18/18 一次通过。

专项 18/18；完整后端 **22 模块 / 144 项全部通过，0 失败、0 跳过**（567.070 秒）。本轮没有重跑原生客户端场景：固定移动端不发这条路由，桌面端这条路径依赖其主进程与计划窗口。而且本服务只提供「只有被 @ 的回答」（`response_mode: "mentioned"`），固定桌面端在这个模式下不会把无点名的补充话发到计划路由（§4.0、§7.4），所以这条闭环目前只有后端契约测试直接调用；要让它出现在真实桌面操作里，还需先支持其他回复模式与相应的讨论调度。矩阵维持 **10 已验 / 13 局部 / 57 未验**。

边界：桌面端本身未驱动，原生计划窗口与补话入口未点过；`cancel-planning`/`groupDiscussionParity` 仍未实现，桌面端安排被新消息顶掉后留下的挂起仍靠两分钟兜底；带模型的规划器、talk 计划与 `skip` 没有；执行端是合成执行器，不验证模型质量、真实双引擎并行、返工审核与人工验收。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_plans`。

## 2026-12-02 话题关注与未读（C04 局部补全）

固定 v0.1.150 移动客户端的 `followThread` 先读群 `snapshot` 得到当前读位，再 `POST /v1/conversations/{id}/read`，提交 `threadRootId/readSeq/following/operationId`。本服务此前只接受前三个字段，`following` 会以 `UNSUPPORTED_CAPABILITY` 拒绝；群 `snapshot` 也只返回主时间线，原版话题索引与未读数拿不到回复。本轮把独立候选补丁并入主线：`thread_follows` 按 `(room,actor,thread)` 持久化账号自己的关注状态；`read` 的 `following` 只改订阅、不推进读位，普通已读仍单调增加，旧设备提交的读位不会覆盖较新的读位；`snapshot` 最近最多 100 条主群消息包含话题回复，普通 `messages` 列表仍按主时间线或指定话题分页；变化由账号作用域的 `read.changed` 传播。非成员不能关注、读状态或查历史，其他群的根消息、回复消息和非法 `following` 值均拒绝。

该候选先在独立工作树以 6ab01780 为基线验证，本轮确认补丁仍可无损应用到 23d82bfc，并在主线重跑：专项 2/2；完整后端 **23 模块 / 146 项全部通过，0 失败、0 跳过**（560.620 秒）。原版未修改的移动客户端走自己的 `followThread`、`markRead` 与 `chatGroupView`，真实回环 HTTPS 与 SQLite，共 21 次实际请求（前 10 次为话题隔离、搜索与表情回归，其余 11 次完成关注、未读、阅读与取消关注）：snapshot 的 reads 带 `following` 且关注不移动读位，两个话题各显示 1 条未读，`markRead` 后读位推进而关注保留，取消关注后读位不变；同一 snapshot 其他账号看不到该关注。集成本轮没有改动实现代码，只核对了补丁上下文与基线并重跑回归。

矩阵维持 **10 已验 / 13 局部 / 57 未验**：C04 仍为局部，成员拼音查找、可点击外链与原生界面未验。边界：原生界面没有点过；关注只影响服务器状态与未读投影，不涉及推送；话题回复仍受成员历史权限限制。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_topic_follow`；原版场景在仓库根执行 `python selfhost/tests/topic_follow.py <v0.1.150 源码> <esbuild>`，PATH 使用可运行 `fetch` 的 Node，`TMPDIR` 指向独立验证目录。

## 2026-12-02 群讨论协议补全：取消挂起（C07 局部补全）

固定 v0.1.150 桌面端只在 `/me` 声明 `capabilities.groupDiscussionParity: 1` 时，才在群消息里带 `mentionsAll`/`planningMode`（`chatServer.ts:5236`）、在判断后 `continue({automatic:true})`（`2908`、`2913`），并在停止判断、被新消息顶替或明确分工失败时调用 `POST /messages/{id}/cancel-planning`（`656-661`、`5265`、`5270`；明确失败带 `failed:true`，`2930`）。本服务此前不声明能力，桌面端取消直接返回，安排中途停止/替换留下的挂起只能等两分钟兜底；产品规则 `bot-group-chat.md:569` 明确只有恢复取消接口才能根治。本轮实现三项并声明能力。

取消把挂起标为已释放但不唤醒任何人：消息保留在时间线，不会再建计划、不会排队普通回答、也不会被两分钟兜底释放；如果兜底已排入普通执行且尚未领取，会置为 `cancelled`，计划已拥有的请求不受影响。已放开（继续或取消）的请求再建计划返回 `409 PLAN_CLOSED`，迟到的安排结果不能复活。只有作者或群主/管理员可取消；已取消、已被兜底释放、从未挂起的消息重复调用都返回成功——桌面端按退避重试直到成功，不能以 `NOT_DEFERRED` 之类错误回应。`mentionsAll` 为布尔值并在消息视图回显；`planningMode` 只接受 `explicit`/`auto`，本服务没有规划器，校验后不保存、不改变分发；直聊拒绝两个字段。

开发中自身错误一处：改契约测试把 `planningMode` 从「应拒绝」改为「应接受」后，同一测试末尾仍断言消息列表为空，全量回归出现 1 项失败；把断言改成「只有这条被接受的消息」后复跑通过。首次全量 **24 模块 / 152 项** 中有 1 失败，修正后全部通过。

专项 6/6；完整后端 **24 模块 / 152 项全部通过，0 失败、0 跳过**（561.995 秒）。桌面进程与真实规划器未运行：证据是固定客户端源码契约加后端真实 HTTP/SQLite 测试。矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 仍为局部；由于回复模式仍是 `mentioned`，无点名消息不会进入自动分工，本能力主要让显式分工的停止/替换/失败不再挂起，并保留 `@全体伙伴` 字段。[讨论协议补全](../chat/DISCUSSION-PARITY.zh-CN.md) · [机器可读结果](../tests/discussion-parity-20261202.json)

边界：桌面端未驱动；`planningMode` 只是协议字段；两分钟兜底只留给桌面崩溃或退出；执行端是合成执行器，不验证模型质量、真实双引擎并行、返工审核与人工验收。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_discussion_parity`。

## 2026-12-02 回复模式与无点名消息（C07 局部补全）

固定 v0.1.150 桌面端从房间读 `replyMode: s.room.response_mode`（`chatServer.ts:2729`），并用它决定一条消息是否叫醒伙伴：`canTrigger = !direct && (分工 || @所有伙伴 || 点名了伙伴 || (没有点名 && response_mode !== 'mentioned'))`（`5201`）。只有 `canTrigger` 为真时，计划进行中的无点名补充话才发到 `plans/{id}/messages`（`5202-5204`），计划判断也才运行（`5208`）。本服务此前只提供 `mentioned`，所以这两条在真实桌面操作里都不可达；产品规则 `bot-group-chat.md` §4.0/§4.1 把 `all`（「大家都可以接话」）列为默认。

本轮把回复模式存进 `room_settings` 并在房间视图返回：`all` 唤醒本群全部伙伴（按成员顺序各一条普通执行），`mentioned` 保持安静，显式点名在两种模式下都只叫目标。本服务未声明 `groupSingleSpeaker`，按 §4.1 处理：话题里无点名的回复同样唤醒全员，话题内点名仍只叫被点名的人。伙伴自己无点名的回答不扇出，否则每条回答都会开启新一轮；伙伴点名其他伙伴仍照常交接。暂存放开（`continue` 或两分钟兜底）按同一模式派发，计划补充话只归属当前步骤、不参与全体派发。`PATCH /v1/conversations/{id}` 接受 `responseMode`；新群与旧库升级都默认 `all`，与产品默认一致；直聊固定 `mentioned` 并拒绝修改；`speakingMode` 仍只接受 `auto`，`sequential` 显式拒绝而不是存成看似生效。

开发中自身错误四处：`test_group_management` 的非法值清单原先把 `responseMode:"all"` 当作应拒绝项，实现后必须改为 `"everyone"`，否则全量回归出现 1 项失败；`test_response_modes` 起初按参与列表断言执行顺序，但建群时 `participants` 先转成集合，成员顺序不保证等于传入顺序，改为按集合断言；最初把 §4.0 单发言队列的「话题里无点名只叫第一位伙伴」套到本服务上，审计能力位后确认本服务未声明 `groupSingleSpeaker`，应按 §4.1 让话题回复同样唤醒全员，已修正代码、测试与文档；`test_member_cards` 用 4 列裸 SQL 写 `room_settings`，`room_settings` 增加到 6 列后全量回归出现 1 个 error，改为显式列名。

专项 10/10；完整后端 **25 模块 / 162 项全部通过，0 失败、0 跳过**（620.172 秒）。原版 v0.1.150 移动客户端经 `upstream_mobile` 校验源码后直接构建，在真实回环 HTTPS 与 SQLite 上调用群设置、发送、读取和计划操作：回复模式 44 次请求、计划操作 78 次请求，发布提交 `0d90a500` 上重跑均 PASS（[移动端证据](../tests/RESPONSE-MODES-MOBILE.zh-CN.md)）。桌面进程与 Android 图形界面未运行。矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 仍为局部。[回复模式](../chat/RESPONSE-MODES.zh-CN.md) · [机器可读结果](../tests/response-modes-20261202.json)

边界：原版的多轮讨论（一轮 3 圈、10 条伙伴消息、「继续讨论」）、服务端讨论队列卡、「群里的 Cindy」与 `@所有伙伴` 的广播开关都未实现；`all` 下一条消息的每位伙伴各答一次，彼此不等待；没有真实规划器；`sequential` 未实现；桌面进程、Android 图形界面、真实多引擎协作与人工验收未验。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_response_modes`。

## 2026-12-02 多轮讨论：圈次、额度与继续讨论（C07 局部补全）

固定 v0.1.150 的本地群把一轮讨论写成可执行规则：最多 3 圈、10 条伙伴消息，每人每圈 1 条，首圈广播并行、点名顺序逐位，第二圈起起点后移、轮流回答，整圈沉默即结束，单伙伴只跑 1 圈（`botGroupChatService.ts:74-75`、`540-544`、`1260-1276`）。服务端群由桌面端计算 `round.canContinue`（`chatServer.ts:2774`），`continueRound` 调 `POST /messages/{id}/continue`（`5553-5559`）；本地群另有 `round-end` 消息（`1279-1285`），而服务端群的 `messageView()` 把 system 消息映射成 `notice`（`1905-1911`），因此该界面没有「伙伴们说完了 · 继续讨论」分隔线与按钮，但协议路由仍需服务端实现。

本轮在服务端实现轮次：`discussion_rounds` 持久化回答者、圈号、圈内游标、已发条数、整圈是否有人发言、失败名单与状态；`group_work` 增加 `round`/`circle` 并把唯一键扩到六列，同一伙伴在下一圈能再次获得机会；旧库打开时重建一次。人类 depth 0 群消息开启一轮，被暂存的请求在释放或两分钟兜底时同样开启；每次执行结算推进圈次，顺序圈逐位入队并把 `context_seq` 推到房间当前序号，后发言者能读到前面的回答。主动停止结束整轮；失败伙伴记入 `dropped`，本轮不再排期；成员被移出或撤权只取消那一条执行；额度用尽后，首圈已排好的迟到回复被丢弃。`continue` 在非暂存消息上按上一轮名单与顺序重开，只有真人能发起，`automatic` 迟到释放不开新轮。新的真人群消息先结束进行中的轮次，再按自身规则开启新一轮，与 §4.2「新的人类消息取代群正在说的话」一致；旧轮排队项取消，运行项收到停止指令，迟到 `complete` 返回 `409`。

开发中自身错误五处：六列唯一键之前漏了 `circle`，同一伙伴第二圈入队被 `INSERT OR IGNORE` 静默丢弃，补列并迁移后修复；建群把参与列表转成集合，成员顺序被哈希打乱，改为保序去重；停止排队中的发言最初会推进圈次、把机会交给下一位，改为 `ends_round` 显式结束；额度守卫最初把已结束的轮次也当成可继续发布，11 位伙伴的测试实际发出 11 条，改为只按 `posted < 10` 判断；加入「新消息取代旧轮」后，两条既有测试仍假设多条人类消息各自排队，受影响的 9 个模块回归出现 1 失败 1 错误，按 §4.2 调整测试后 73 项全过。另由独立负向探针在发布前发现伙伴可以自行续轮，按 §4.2 增加「仅真人、真人源消息、`automatic` 不重开」三项校验后复跑通过。

独立审阅又发现三处并已修复：停止并行首圈中的一支发言时，同轮其他已排队发言仍会发布（现在结束轮次会撤销同轮排期、运行中的标为停止，且 `_round_has_room` 要求轮次仍为 `active`）；`@所有伙伴` 在固定桌面端会展开成点名列表，被误当成点名而串行（现在按 `mentionsAll` 保持首圈并行）；更早的暂存请求在两分钟兜底释放时会在新讨论旁另开一轮（现在新消息同时取消更早的暂存，释放时也拒绝在已有活动轮次时叠加，续轮同样不叠加）。三项各补测试：17、18、19–21。

专项 21/21；完整后端 **26 模块 / 183 项全部通过，0 失败、0 跳过**（510.07 秒）。原版协议验收用固定 v0.1.150 未修改移动客户端构建 bundle，在真实回环 HTTPS 与 SQLite 上两账号、两位合成伙伴执行 66 次请求 PASS（首圈上下文、跨账号投影、圈次轮换、3 圈上限、桌面 `continueRound` HTTP 形状、重复操作不叠加、自动释放与伙伴续轮被拒），负向探针 38 次请求 PASS，合计 104 次。[讨论轮次](../chat/DISCUSSION-ROUNDS.zh-CN.md) · [机器可读结果](../tests/discussion-rounds-20261202.json) · [原版协议结果](../tests/discussion-rounds-native-20261202.json)

边界：桌面与移动图形界面未运行；服务端群没有 `round-end` 分隔线和继续按钮；没有讨论队列卡、§4.0 单发言队列与「群里的 Cindy」；额度只计轮次调度，手交回复不占额度；执行端是合成 worker，不验证模型质量、真实多引擎协作与人工验收。矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 仍为局部。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_discussion_rounds`；原版场景在仓库根执行 `python selfhost/tests/upstream_discussion_rounds.py --upstream <v0.1.150 源码> --esbuild <esbuild>`，负向加 `AINDY_ROUND_PROBE=1`。

## 2026-12-02 单发言队列：一次只有一位伙伴说话（C07 局部补全）

固定 v0.1.150 的产品规则把服务器群写成可执行的队列（`docs/product-rules/bot-group-chat.md` §4.0，约 211–262 行）：服务端声明 `capabilities.groupSingleSpeaker: 1` 后，§4.0 取代 §4.1–4.2 的回答者选择、同时想与自动续圈。本服务此前不声明，群消息一直按讨论轮次派发。本轮实现该能力，作为部署级开关：`AINDY_SINGLE_SPEAKER=1` 时 `/me` 声明能力，所有人类群消息由 `work_queue.start_talk` 派发；不设置时保持原讨论轮次，既有部署行为不变。

队列复用既有计划表：一张 `kind='talk'` 卡，每位被唤醒伙伴一步，`task` 为空，答案是独立消息。主群点名多位、或 `all` 群无点名时建卡；只有一位可答伙伴直接回答，不建卡；`mentioned` 群无点名保持安静，也不动正在等待的队列；话题不建队列，点名多位依次回答，`all` 无点名只排第一位。服务端自动接续前 5 步，第 6 步起转 `waiting`，客户端 `continue` 释放下一步；等待中的队列遇到新问题先结束旧队列再另排；卡片运行中收到发起人/管理员在 `all` 群的无点名消息时记入 `group_plan_notes`，不另开卡；`NO_REPLY` 用显式 `resultMessageId: null` 表达，客户端据此显示「跳过」。卡片级停止要求发起人且每个未完成步骤的伙伴都属于本人，单条执行停止仍只允许伙伴主人；群主/管理员不获得额外停止权。

开发中自身错误三处：新消息取代旧请求时，`end_rounds` 与「释放更早暂存」原本同处一个条件，开启单发言后被一起跳过，更早的 `deferExecution` 请求会在两分钟兜底时另答，拆开条件并补测试；`plans.act` 里「跳过属于本服务不提供的队列」的注释已过期，改为说明未声明 `supportsPendingSkip`；新增测试最初按 `request` 读取计划视图，实际字段是 `request_text`，修正后通过。

专项 16/16；完整后端 **27 模块 / 199 项全部通过，0 失败、0 跳过**（727.737 秒），套件未设置 `AINDY_SINGLE_SPEAKER`，新模块自行打开开关。矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 仍为局部：真实双引擎、独立执行机与原生界面未验。[单发言队列](../chat/SINGLE-SPEAKER.zh-CN.md) · [机器可读结果](../tests/single-speaker-20261202.json)

边界：能力位默认关闭；补充话只记入卡片，领取执行的返回里没有补充内容，不能中断正在进行的模型调用；`supportsPendingSkip` 未声明，「跳过」不可用；卡片停止没有「只停自己的那几步、其余继续」；「群里的 Cindy」分支未实现；工作安排卡 §7.4 沿用旧实现；真实桌面/手机界面未端到端驱动，证据是固定客户端源码契约与后端真实 HTTP/SQLite 测试；执行端是合成执行器，不验证模型质量、真实双引擎协作与人工验收。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `AINDY_SINGLE_SPEAKER=1 python -m unittest -v test_single_speaker`。
## 2026-12-02 群消息个人通知偏好：按人设置 all / mentions / none（§8.5 局部补全，已合入主线）

固定 v0.1.150 的产品规则（`docs/product-rules/bot-group-chat.md` §8.5）把群通知写成个人设置：`/me` 声明 `groupNotificationSettings: 1`，客户端用既有的 `POST /conversations/{id}/read` 带 `notificationMode` 写入本人偏好；三档 `all`、`mentions`、`none`；未手动设置时十位已加入的真人起默认 `mentions`（不计伙伴），显式选择即使等于默认也保留；设置不推进读位、不改话题关注、不影响其他成员或房间本身的默认值。本服务在此之前没有该能力位。

实现：`reads` 表增加 nullable `notification_mode` 列，旧库打开时自动迁移；`default_notification_scope` 统计已加入真人（≥10 为 `mentions`）；快照投影 `room.default_notification_scope` 与 `reads` 的 `muted`/`notification_scope`；`read` 接受 `notificationMode`，要求主线程、无 `following`、真人、群聊，写入偏好但不移动读位，`read.changed` 在本人 actor scope 发布 `readSeq`/`threadRootId`/`following`/`muted`/`notificationScope` 完整状态；普通读位写入保留偏好；直聊、伙伴、非成员、撤权、话题通知写入与非法值拒绝。

开发中自身错误一处：隔离候选合入时主树在相邻行新增了单发言开关，首次 `git apply` 因上下文不匹配失败；保留原补丁，缩窄上下文重新生成后 `git apply --check` 通过再合入，没有手工改动无关代码。

验证（均在合并后的主树上）：专项 `test_group_notifications` 3/3（旧库迁移与重启、读位/话题关注独立、撤权与直聊拒绝）；受影响四模块 24/24（合同 8、通知 3、个人代答 11、话题关注 2，216.0 秒）；固定原版 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 111 次请求 PASS（十真人门槛不计伙伴、三档、显式默认值保留、同账号两实例同步、读位不变、普通读位不覆盖偏好、actor scope 事件、非法与越权拒绝、房间隔离）；随后完整后端 **28 模块 / 202 项全部通过，0 失败、0 跳过（959.578 秒）**。[群通知设置](../chat/GROUP-NOTIFICATIONS.zh-CN.md) · [机器可读结果](../tests/group-notifications-20261202.json)

边界：只验证服务端协议、持久化与原版客户端投影；系统通知投递、APNs、Android 推送、灵动岛与图形界面未验；执行端与既有测试一致为合成 worker。矩阵维持 **10 已验 / 13 局部 / 57 未验**。

复跑：在 `selfhost/chat` 执行 `python -m unittest -v test_group_notifications`；原版场景在仓库根执行 `python selfhost/tests/upstream_notifications.py --upstream <固定 v0.1.150 checkout> --esbuild <esbuild>`。

## 2026-12-02 单发言队列：固定移动端的回环验收（C07 局部补强）

在 §4.0 队列实现之上，用固定 v0.1.150 未修改移动客户端（`apps/mobile/src/chat/chatServerClient.ts`，blob `11ed96bd`；订阅 `d418f57b`）在真实回环 HTTPS 与 SQLite 上验收：`/me` 声明 `groupSingleSpeaker: 1`，客户端 `adopt` 读到后 `lifecycleCapabilities().singleSpeaker` 为真；`all` 群无 @ 消息由服务端建一张 6 人 `kind=talk` 队列卡，只有队首入队执行；执行端以合成 worker 领取并完成前 5 步，每步完成后才排下一位，第 3 位以空内容完成（`NO_REPLY`），客户端投影记 `resultMessageId: null`；前 5 步完成后计划进入 `waiting`、`current_step=4`，第 6 步保持 `pending` 且无排队执行；发起人通过客户端 `actPlan(continue)` 释放第 6 步并完成，计划 `done`；普通受邀成员投影 `canManage=false`，看不到管理入口；等待中的队列遇到新问题先 `stopped` 旧队列再开新队列，新队列只有队首入队。

共 80 次真实 HTTPS 请求 PASS（两账号、六伙伴、两轮续跑），在已发布提交 `fb52a9fa` 上复跑通过。该场景只驱动固定客户端的数据层与投影，不驱动图形界面、系统通知或真实模型；执行端是合成 worker。[单发言队列](../chat/SINGLE-SPEAKER.zh-CN.md) · [机器可读结果](../tests/single-speaker-native-20261202.json)

复跑：在仓库根执行 `python selfhost/tests/upstream_single_speaker.py --upstream <固定 v0.1.150 checkout> --esbuild <esbuild>`；脚本自行设置 `AINDY_SINGLE_SPEAKER=1` 并使用隔离临时目录。

## 2026-12-02 讨论队列的跳过：只跳自己伙伴的未开始发言（C07 局部补全，已合入主线）

固定 v0.1.150 移动客户端 `apps/mobile/src/chat/chatServerClient.ts`（blob `11ed96bd`）的 skip 分支只对 `kind='talk'` 的 `running` / `waiting` 卡开放：跳过未来 `pending` 步骤要求服务端在卡片上声明 `supportsPendingSkip === true` 且不提交 `executionId`；跳过当前队首只允许它仍为 `queued`，并须提交与 `activeExecution` 一致的 `executionId`。客户端计划层还要求调用者是发起人或群管理，步骤归属由 `mayStopWork` 判定；对个人伙伴只看 `isOwned`，群管理不获得额外停止权，与 §4.0（2026-11-16 修订）「单步跳过同样检查该步的归属」一致。

实现：talk 卡片声明 `supportsPendingSkip`；`act` 的 skip 分支复核卡片版本、步骤位置与状态、该步骤伙伴的主人、当前执行是否已被领取。未来步骤只标 `skipped`、不创建执行；当前 `queued` 执行先取消再标 `skipped`，随后按原顺序推进；`continue` 接受当前步为 `done` 或 `skipped`；等待期间跳过最后一个未完成的 `pending` 步骤即关闭卡片；`skipped` 不计入整卡停止的归属检查；只影响 talk 队列，工作分工卡不变。

合入时修订一处文档口径：候选写「复核群管理权限」，与固定客户端对个人伙伴只看主人的判定不符；改为「该步骤伙伴的主人」，并注明客户端计划层另要求发起人或群管理，服务端未放宽边界。服务端本身已按主人检查，代码无需改动。

验证（合并后的主树）：专项 `test_owned_queue_skip` 20/20（原有单发言 16 项与新增 4 项）；受影响四模块 62/62（合同 8、计划 18、单发言 16、跳过子类 20，224.155 秒）；固定原版移动客户端在真实回环 HTTPS/SQLite 上 67 次请求 PASS（未来 pending 与当前 queued 跳过、普通成员拒绝、被跳过的伙伴不可领取、剩余伙伴按序执行、等待期间跳过最后一步关闭卡片）；随后完整后端 **29 模块 / 222 项全部通过，0 失败、0 跳过（875.440 秒）**。[讨论队列跳过](../chat/OWNED-QUEUE-SKIP.zh-CN.md) · [机器可读结果](../tests/owned-queue-skip-native-20261202.json)

边界：已领取的执行不能用 skip 停止；不实现「正在执行的伙伴部分停止后续跑」；固定客户端在计划层仍要求发起人或群管理，非发起人/非管理的伙伴主人没有跳过入口；真实桌面/手机图形界面、真实模型与人工验收未做，C07 仍为局部。

复跑：在仓库根执行 `python selfhost/tests/upstream_owned_queue_skip.py --upstream <固定 v0.1.150 checkout> --esbuild <esbuild>`；在 `selfhost/chat` 执行 `AINDY_SINGLE_SPEAKER=1 python -m unittest -v test_owned_queue_skip`。

## 2026-12-02 群里的 Cindy：每群一个公共助手（§9 首片）

固定 v0.1.150 的产品规则（`docs/product-rules/bot-group-chat.md` §9）把群里的 Cindy 定义为一个不属于任何账号的公共 bot：`/me` 同时声明 `capabilities.groupAssistant: 1` 与顶层 `groupAssistantActorId`；成员视图 `assistant: true`；房间 `assistant` 开关缺省为开；管理的 `PATCH /conversations/:id` 可写 `assistant`。只有 requester 自己的账号能领取、续租和结算它的执行（`bot_id = groupAssistantActorId`，`requester_id` 是真人）；停止入口只对请求人；群主/管理员没有额外停止权。规则同时规定：新建的群默认开，服务端升级前已有的群默认关、接话方式不变；`mentioned`、明确 @、@所有伙伴、话题定向回复与分工都不变。

实现（部署开关 `AINDY_GROUP_ASSISTANT=1`）：Cindy 使用固定 `uuid5` 的单一公共演员，所有群共用；新建群自动加入；首次启用时用一次性迁移把当时已存在的群写为关闭，之后新建的群默认开。未点名 `all` 消息只派 Cindy，不排伙伴队列；`mentioned` 未点名保持安静；明确 @ 伙伴仍按原点名派发；`mentionedAll` 分支未改。开关关闭时移除成员并撤销它尚未完成的执行，重新打开还原同一身份。成员视图的 `ownerActorId` / `ownerName` 为空，客户端显示朴素「Cindy」；`/actors` 不返回它，成员管理不能移除、封禁或改角色。公共 Cindy 没有账号：发起人用自己的账号加 `X-Chat-Actor` 领取，服务端只返回 `requested_by` 为该账号的执行，完成/心跳同样校验；用 Cindy 身份做领取/执行以外的写请求一律拒绝，普通伙伴仍走严格的账号归属检查。讨论队列中 Cindy 的步骤按计划发起人判定跳过与整卡停止归属。

验证（最终代码）：专项 `test_group_assistant` 6/6（公共身份与能力位、未点名只派 Cindy、@Cindy 单回合且仅请求人可停、开关关闭恢复伙伴派发并可再开、助手不能按普通成员移除、升级前已有的群保持关闭而升级后新建的群默认开启）；受影响后端 10 模块 99/99（合同、计划、单发言、跳过、回复模式、通知、生命周期、工作队列、运行控制、runner API，425.9 秒）；固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 56 次请求 PASS（能力与同一身份、未点名只派 Cindy、请求人领取完成并投影为 Cindy、`mentioned` 未点名安静、非请求人停止 403、原生设置关闭恢复伙伴、重开还原身份）；随后完整后端 **30 模块 / 228 项全部通过，0 失败、0 跳过（1065.262 秒）**。执行器为合成 worker。[群里的 Cindy](../chat/GROUP-ASSISTANT.zh-CN.md) · [机器可读结果](../tests/group-assistant-backend-20261202.json)

边界：本片不声明 `groupAssistantDevice`，没有 `assistantComputers`、`/assistant-device`、设备选择与等待提示；固定桌面在该能力缺失时不会领取公共 Cindy 的回合，故部署开关默认关闭，开启时需由受控执行器领取。未实现任务卡与以 Cindy 身份发任务卡/附件消息（`actingFor` 已由同日后续小节补齐）；回复 Cindy 消息的隐式点名依赖客户端显式提交 mentions，未单独扩展。真实桌面/手机图形界面、真实模型与人工验收未做；矩阵维持 **10 已验 / 13 局部 / 57 未验**，C07 仍为局部。

复跑：在仓库根执行 `python selfhost/tests/upstream_group_assistant.py --upstream <固定 v0.1.150 checkout> --node <node> --esbuild <esbuild>`；在 `selfhost/chat` 执行 `AINDY_GROUP_ASSISTANT=1 python -m unittest -v test_group_assistant`。

## 2026-12-02 单发言队列：本人停止运行中发言并继续

固定 v0.1.150 的 §4.0 / §4.4 规定个人伙伴只由主人停止、其他成员的执行继续。原实现在单条执行 `control` 的 `stop` 上把当前 talk 步标为失败并停在等待，执行端确认取消后也没有推进计划。现改为：未领取的执行立即撤销；已领取的执行进入 `stopping`，拒绝迟到完成，等执行端确认 `cancel` / `fail` 或租约过期结算后把该步记为 `skipped`，再按既有规则推进（前五位自动，第六位起等待）。整卡停止、普通失败、非显式撤权仍走原路径，归属检查与执行代次不放宽。

验证：专项 `test_owned_running_stop` 19/19（继承单发言 16 项 + 新增 3 项，81.437 秒）；受影响 8 模块 98/98（合同、计划、单发言、跳过、新停止、工作队列、运行控制、群助手，414.697 秒）；固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 42 次请求 PASS（本人停止、取消前不并发下一位、迟到回复 409、下一位继续、他人伙伴受保护）；随后完整后端 **31 模块 / 247 项全部通过，0 失败、0 跳过（1021.876 秒）**。执行器为合成 worker，无真机图形界面、真实模型或人工验收。[本人停止运行中发言](../chat/OWNED-RUNNING-STOP.zh-CN.md) · [机器可读结果](../tests/owned-running-stop-20261202.json)

复跑：在仓库根执行 `python selfhost/tests/upstream_owned_running_stop.py --upstream <固定 v0.1.150 checkout> --esbuild <esbuild>`；在 `selfhost/chat` 执行 `python -m unittest -v test_owned_running_stop`。

## 2026-12-02 群里的 Cindy：每位成员选择执行电脑（§9 第二片）

固定 v0.1.150 的协议（`docs/dev-rules/protocol-compatibility/group-assistant-device.md`）要求：`/me` 声明 `capabilities.groupAssistantDevice: 1`；群快照给本人 `room.assistant_device_id` 与 `assistantComputers`；桌面建群或加群带 `X-Chat-Desktop: 1`，服务端只从已认证会话取设备；群设置提交 `POST /conversations/:roomId/assistant-device`（`operationId`、`deviceId`）；首次执行尚未指定电脑时，服务端保留请求并发 `unbound` 提示，选择电脑后原请求继续；其他群成员和其他群的设置各自独立。

实现（部署开关 `AINDY_GROUP_ASSISTANT_DEVICE=1`，需同时开启 `AINDY_GROUP_ASSISTANT=1`）：新增 `account_devices` 与 `room_assistant_devices` 两张表，迁移为原地新增；`assistant_computers` 合并账号登录会话与桌面报告过名字的设备，快照只返回本人的电脑；绑定路由只接受会话本人、群成员、已启用 Cindy 的群，普通请求只能绑定本账号已有的设备，桌面建群/加群在 `X-Chat-Desktop: 1` 时自动绑定会话设备；公共 Cindy 的领取只由请求人发起，且仅在领取设备等于该群为该成员绑定的电脑时成功，未绑定的回合置 `needs_input`、写一条 `cindy.group-assistant` 的 `executor_unavailable` 卡片（`requesterId` 为请求人、`reason: unbound`），绑定后 `release_waits` 放行本人该群全部等待请求；执行视图记录并返回 `executor.deviceId`；已领取租约的重复 claim 与 heartbeat/complete 等写入都要求同一设备，且在返回幂等回执前校验；升级前 `device` 为空的旧租约继续；等待中的 `needs_input` 可由请求人直接取消（不再进入无租约的 `stopping`），关闭 Cindy 时也一并取消。

验证（最终代码）：专项 `GroupAssistantDevice` 6/6（27.337 秒；能力位与本人设备、未绑定等待与卡片、绑定后放行且只在绑定设备领取、同账号另一设备领取为 null、拒绝非本人设备、桌面建群与加群自动绑定、关闭开关取消等待）；独立复核 `AssistantDeviceReview` 2/2（8.939 秒；另一设备重放 claim 与 heartbeat 均 403，等待项停止即取消且绑定后不复活），复核先在隔离快照上复现两项失败再修复；模块 `test_group_assistant` 12/12，连同复核模块 14/14（66.203 秒）；受影响后端 10 模块 92/92（418.311 秒）；固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 45 次请求 PASS（能力与设备、快照电脑列表、`assistantDeviceWaits`、其他成员不可见、原生 `assistantDevice` 绑定放行、仅绑定设备领取并带 `executor.deviceId`、回答投影为 Cindy），首片原生脚本 56 次请求仍 PASS；随后完整后端 **32 模块 / 255 项全部通过，0 失败、0 跳过（1149.601 秒）**。执行器为合成 worker。[群里的 Cindy：每位成员选择执行电脑](../chat/GROUP-ASSISTANT-DEVICE.zh-CN.md) · [机器可读结果](../tests/group-assistant-device-20261202.json)

边界：未实现 `reason: 'offline'`（服务端没有独立在线状态目录，只以哪台电脑来领取为信号）；等待中的 `needs_input` 没有超时，上游也把 `unclaimed_timeout` 限定在 `queued`，属已知服务端遗留。真实桌面/手机图形界面的电脑选择与卡片、真机、真实模型与人工验收未做；矩阵维持 **10 已验 / 13 局部 / 57 未验**。

复跑：在仓库根执行 `python selfhost/tests/upstream_group_assistant_device.py --upstream <固定 v0.1.150 checkout> --node <node> --esbuild <esbuild>`；在 `selfhost/chat` 执行 `AINDY_GROUP_ASSISTANT=1 AINDY_GROUP_ASSISTANT_DEVICE=1 python -m unittest -v test_group_assistant.GroupAssistantDevice`。

## 2026-12-02 群里的 Cindy：回答归属 actingFor（§9 第三片）

固定 v0.1.150 的产品规则（`docs/product-rules/bot-group-chat.md:930`）规定：公共 Cindy 的消息带 `actingFor`——它替谁说话，用于判断这条回答里的任务能否被打开，不是个人 AI 代答身份；作者仍显示朴素 Cindy。桌面端字段见 `apps/desktop/src/main/maker-ipc/chatServer.ts:99-100`（`{actorId, name}`），可打开性判断在 `:1955-1956`。

实现：`store.post` 新增可选 `acting_for`，只有群里的公共 Cindy 能写（否则 `ASSISTANT_REQUIRED` 403），落库为消息体 `actingFor: {actorId, name}`；执行完成的回帖按 `requested_by` 传入；未绑定电脑的 `executor_unavailable` 提示同样带该字段。普通伙伴与真人的消息不受影响，也没有新增能力位——字段只出现在 Cindy 的回复上，旧客户端按未知字段忽略。

验证（最终代码）：`test_group_assistant` 13/13，连同复核模块 15/15（68.357 秒）；固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 46 次请求 PASS（新增断言：回帖在原始消息体里带 `actingFor`，作者仍是 Cindy）；完整后端 **32 模块 / 256 项全部通过，0 失败、0 跳过（1144.513 秒）**。

边界：`actingFor` 只覆盖 Cindy 自己写的回复与提示；任务卡与卡片话题里的消息、附件上传仍未实现；`name` 取写入时的账号显示名，之后改名不回溯旧消息。真实桌面/手机图形界面、真机、真实模型与人工验收未做；矩阵维持 **10 已验 / 13 局部 / 57 未验**。

## 2026-12-02 群里的 Cindy：选中的电脑离线时提示（§9 第四片）

固定 v0.1.150 的协议（`docs/dev-rules/protocol-compatibility/group-assistant-device.md:7`）要求：请求保留期间，选中的电脑离线时用 `reason: 'offline'` 的 `executor_unavailable` 提示；它与 `unbound` 共用同一张 `cindy.group-assistant` 卡（`schemaRevision 1`），只有请求人可见。在线信号来自桌面带 `deviceName` 的 `/executions/availability` 探测（`apps/desktop/src/main/maker-ipc/chatServer.ts:4517`）。

实现：新增 `device_presence` 表，`availability` 每次按已认证会话记录该设备的时间；`availability` 现在也接受公共 Cindy 的探测（队列按请求人过滤，不暴露他人）。当一次领取来自本账号的另一台电脑、而该群绑定电脑超过 90 秒没有探测（桌面空闲时最多每 60 秒探测一次，见 `chatWorkPolling.ts:85`），服务端写一条 `reason: 'offline'` 的提示并把该回合留在 `queued`；同一回合只提示一次（`group_work.offline_notice`），电脑回来后照常领取。

验证（最终代码）：`test_group_assistant` 14/14，连同复核模块 16/16（77.965 秒）；固定 v0.1.150 未修改移动客户端 47 次请求 PASS（新增：绑定后另一台电脑领取时收到一次 `offline` 提示，`requesterId` 与 `actingFor` 均为请求人）；完整后端 **32 模块 / 257 项全部通过，0 失败、0 跳过（1673.829 秒）**。

边界：在线判据是「最近一次探测」而不是真实网络状态；90 秒窗口按客户端最大空闲探测间隔的 1.5 倍取，属服务端选择；提示只由领取或探测事件触发，账号完全没有任何客户端活动时不会产生提示；`needs_input` 仍无超时。真实桌面/手机图形界面、真机、真实模型与人工验收未做；矩阵维持 **10 已验 / 13 局部 / 57 未验**。

## 2026-12-04 客户端重启后凭据重新装载与失效重新验证（A05 已验）

A05 的判据是「凭据重新装载，失效时重新验证而不丢失账号归属」，操作入口为登录后重启客户端，所需环境为隔离系统凭据存储。此前的 2026-12-02 证据只覆盖服务进程重启；本轮补上客户端凭据库与客户端进程重启。

在私有 D-Bus 会话中启动全新的 GNOME Keyring 登录集合，`XDG_DATA_HOME` 指向本轮临时目录；使用 Host 的真实 safeStorage 边界（`apps/host/src/credentials/store.mjs`、`session.mjs`、`auth/refresh.mjs`）和固定 v0.1.150 原版认证客户端，账号与流量均为 `example.invalid` 合成数据。每个客户端阶段是独立 Node 进程，因此重新装载发生在真实客户端重启后；服务进程也在同一个 SQLite 库上停止并重启。

| 步骤 | 观察结果 |
| --- | --- |
| 验证码登录 | 会话经钥匙串支持的边界写成桌面 `safeStorage` 的 `v11` 密文，权限 0600；`/api/me` 与群聊 `/v1/me` 是同一 actor。 |
| 重启客户端并重启服务 | 客户端从钥匙串重新装载会话，向重启后的服务刷新并轮换刷新凭据，仍是同一账号。 |
| 服务撤销该登录 | 刷新存储的凭据得到确定性 401。 |
| 等待真实一分钟限制后重新验证同一地址 | 回到原成员与原群聊 actor，没有新建账号。 |
| 再次重启客户端 | 重新验证后的凭据再次装载并刷新成功。 |
| 移除钥匙串条目 | 存储以 `CREDENTIAL_STORE_UNAVAILABLE` 拒绝，不回退明文。 |

五个客户端阶段共 14 次认证与群聊请求，结果 PASS。A05 由「局部」升为「已验」；按 `selfhost/parity/check.py` 当前为 **18 已验 / 24 局部 / 38 未验**。认证相关模块 `test_auth`、`test_signup`、`test_qr_login` 共 **15/15 通过（378.158 秒）**，其中包含控制器指定的 `test_auth.PersonalLogin.test_refresh_survives_service_restart`。完整后端套件在共享高负载主机上启动后未在本次窗口内跑完，已停止，不据此声明全量回归。[机器可读结果](../tests/client-credential-restart-20261204.json)

边界：Electron 图形界面及其 `safeStorage` 调用、macOS Keychain、Windows DPAPI、丢失邮箱后的账号恢复、组织 SSO 与账号切换未验；A05 源码中的连续不可读升级状态机未单独驱动。证据记录的是 Host 对桌面 safeStorage 布局的真实读写，不是 Electron API 本身。

复跑：在仓库根执行 `python selfhost/tests/client_credential_restart.py --upstream . --esbuild <esbuild> --zod <zod@4.3.6> [--secret-tool <secret-tool>]`；需要 `dbus-run-session`、`gnome-keyring-daemon`、`libsecret-tools` 与 `aiosmtpd==1.4.6`。
