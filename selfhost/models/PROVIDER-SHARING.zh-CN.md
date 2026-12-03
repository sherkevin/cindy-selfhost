# 共享供应商授权、成员预算与模型选择入口（M05/N09）

本模块是 Cindy v0.1.150 provider-sharing / member-budget 规则在 selfhost
模型子系统的冻结子集：

- 分享者显式配置 provider、允许的模型、成员和成员预算；
- 成员只得到无凭证的 route 描述，看不到 provider 密钥、凭证环境变量值、
  endpoint 或其他成员的用量；
- 成员每次完成请求用同一种执行回执入账；输入+输出 token 在 SQLite 事务中
  原子扣减，达到上限后下一次请求拒绝；
- 撤销、暂停、到期和失败回执都有明确结果，失败不会错误扣费，重启后保留。

## 1. 上游依据与实际复用

| 上游 | 复用内容 | 本席差异 |
| --- | --- | --- |
| `docs/product-rules/provider-sharing.md` | 分享者/成员/申请/模型授权/撤销/用量归属的产品语义 | 只交付 selfhost JSON/CLI；不接入 Desktop 申请审批、relay、账号池或远程执行 |
| `docs/product-rules/provider-sharing-direct-execution.md` | 授权代次、显式成员、撤销/到期和远端 route 的边界 | 不实现 device-link/WebRTC/远程主机，只返回 route 描述 |
| `docs/provider-share-member-budget.md` | 成员预算按已记录输入+输出 token、缓存排除、窗口、失败不补账 | 同时支持显式绝对预算（token 或 USD/CNY）和上游 `basis: member-input-output-7d` 百分比规则；窗口按 UTC 自然日（自托管简化），见 §4 |
| `apps/desktop/src/shared/providerShareBudget.ts`、`providerShareBudgetCalculation.ts`、`providerShareBudgetService.ts` | 预算 basis、阈值、空账本、不可用账本和首次请求语义 | 代码为 Python 标准库投影，不复制 Electron/TypeScript 运行时代码 |
| `selfhost/models/model_groups.py` | 显式模型 allowlist、模型/引擎字段、无默认回退 | 供应商分享直接按 share 的模型 allowlist 校验，不复用 group 的自动切换 |
| `selfhost/models/usage_ledger.py` | 回执字段归一化、token/cost/去重和脱敏 | 分享账本只保留 share/member 所需的账本字段，独立 SQLite 文件 |

`provider-sharing.example.json` 是完整配置示例；其中只有凭证环境变量**名字**，
没有密钥值、endpoint 或私有路径。

## 2. 配置

```json
{
  "schemaVersion": 1,
  "providers": {
    "provider-a": {
      "label": "Synthetic shared provider",
      "engine": "claude-code",
      "credentialEnv": "SYNTHETIC_PROVIDER_KEY",
      "ownerProfileId": "shared-owner",
      "ownerProviderId": "provider-a"
    }
  },
  "shares": [{
    "shareId": "share-a",
    "ownerAccountId": "owner-a",
    "providerId": "provider-a",
    "models": ["model-a", "model-b"],
    "status": "active",
    "expiresAt": null,
    "members": [{
      "memberId": "member-a",
      "status": "active",
      "expiresAt": null,
      "grantedAt": "2026-12-02T00:00:00Z",
      "budget": {"unit": "tokens", "limit": 1000, "windowDays": 7}
    }]
  }]
}
```

- 只读/只写 allowlist 字段；未知字段（包括 `apiKey`、`token`、`baseUrl`）
  被 `SHARE_CONFIG_INVALID` 拒绝，避免把密钥或私有位置写入配置。
- `credentialEnv` 只是环境变量名，不会读取或解析它的值；分享成员的选择输出
  不包含这个字段。
- `ownerProfileId`/`ownerProviderId` 绑定 owner-local Runner 可接受的本机 profile
  与 profile 内 provider 身份；`run` 在启动模型前必须精确匹配，否则拒绝
  （`OWNER_PROFILE_UNBOUND`/`OWNER_PROFILE_MISMATCH`/`PROVIDER_MISMATCH`）。
- `models` 是分享的显式 allowlist；没有默认模型、目录扩展或跨分享回退。
- 成员 `status` 为 `active` / `paused` / `revoked`；`expiresAt` 到期即拒绝新的
  select/record（失败审计仍可按 §5 记录，但不扣预算）。
- `budget` 有两种形式：
  - 绝对预算：`{"kind":"absolute","unit":"tokens|USD|CNY","limit":N,"windowDays":7}`；
    兼容 `limitTokens`/`limitUsd`/`limitCny` 别名。
  - 上游成员占比规则：`{"basis":"member-input-output-7d","enabled":true,
    "recommendedModel":"model-b","rules":[{"id":"r","models":["model-a"],
    "maxPercent":80}]}`；每个模型单独规则，1–100，100 表示不限制。
- `windowDays` 1–31；上游占比规则固定使用 7 天。
- 所有者自身用 `--account <owner>` 可走 owner route；owner 不受成员预算限制。

## 3. CLI

```sh
# 所有者建立一个分享（只写 credentialEnv 名称，不写密钥）
python selfhost/models/provider_sharing_cli.py share-set \
  --config /data3/.../provider-sharing.json --share share-a --owner owner-a \
  --provider provider-a --label 'Synthetic shared provider' --engine claude-code \
  --credential-env SYNTHETIC_PROVIDER_KEY \
  --owner-profile shared-owner --owner-provider provider-a --models model-a,model-b \
  --expires-at 2026-12-31T00:00:00Z

# 显式授权的成员预算
python selfhost/models/provider_sharing_cli.py member-set \
  --config /data3/.../provider-sharing.json --share share-a --member member-a \
  --unit tokens --limit 1000 --window-days 7

# 可信账户认证边界（合成认证器；真实部署替换为登录/认证服务）
# 32 字节随机 key，文件 0600；key 值不进入输出/状态/回执
python selfhost/models/provider_sharing_cli.py principal-issue \
  --config /data3/.../provider-sharing.json --auth-key /data3/.../auth.key \
  --account member-a --share share-a --model model-a \
  --expires-at 2026-12-03T12:05:00Z --now 2026-12-03T12:00:00Z

# 成员模型选择：principal 来自认证器，route/ticket 无供应商密钥
python selfhost/models/provider_sharing_cli.py select \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --model model-a --principal "$PRINCIPAL" \
  --auth-key /data3/.../auth.key --now 2026-12-03T12:00:00Z

# 完成回执入账（原生 usage ledger 形状或直接 token 参数）
# 推荐使用 select 返回的 executionTicket；迟到回执仍会入账，但不再放行新请求
python selfhost/models/provider_sharing_cli.py record \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --execution-ticket "$TICKET" --auth-key /data3/.../auth.key \
  --receipt /data3/.../native-result.json --now 2026-12-03T12:00:00Z
python selfhost/models/provider_sharing_cli.py record \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --principal "$PRINCIPAL" --auth-key /data3/.../auth.key \
  --receipt-id r-1 --model model-a --input-tokens 60 --output-tokens 10 \
  --now 2026-12-03T12:00:00Z

# owner-local runner：验证 ticket、用本机私有 profile 执行，并自动入账
python selfhost/models/provider_sharing_cli.py run \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --execution-ticket "$TICKET" --auth-key /data3/.../auth.key \
  --profile-dir /data3/.../private-profiles --profile shared-owner \
  --state-dir /data3/.../runner-state --prompt-file /data3/.../short-prompt.txt \
  --receipt-id real-short-1 --max-budget-usd 0.2 --now 2026-12-03T12:00:00Z

# 状态 / 用量 / 撤销
python selfhost/models/provider_sharing_cli.py status \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --principal "$PRINCIPAL" --auth-key /data3/.../auth.key \
  --now 2026-12-03T12:00:00Z
python selfhost/models/provider_sharing_cli.py usage \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite --share share-a
python selfhost/models/provider_sharing_cli.py revoke \
  --config /data3/.../provider-sharing.json --share share-a --member member-a \
  --now 2026-12-03T12:00:00Z
```

所有命令输出稳定 JSON；`select` 返回 provider label/engine/model、credential
source 和 authorization，不返回 provider key 或 endpoint。预算拒绝退出码 2，
并返回 `MEMBER_BUDGET_EXCEEDED`/`BUDGET_UNAVAILABLE` 及已用量/限额。

### 正常 Chat 登录成员入口

真实 Chat 服务（`selfhost/chat`）的 personal email login 签发 access token；成员不再手工
提供 account。先启动隔离 Chat 服务并正常登录，把 access token 写入 `0600` 文件：

```sh
python selfhost/chat/server.py --db /data3/.../chat.sqlite init-email \
  synthetic-member@example.test "Synthetic Member"
# 用正常 email-code 登录取得 access token 后写入 /data3/.../chat.token（0600）
python selfhost/models/provider_sharing_cli.py member-run \
  --config /data3/.../provider-sharing.json --state /data3/.../share.sqlite \
  --share share-a --model tencent-cloud/deepseek-v4.1-flash-1017 \
  --chat-url http://127.0.0.1:3018 --chat-token-file /data3/.../chat.token \
  --auth-key /data3/.../auth.key --profile-dir /data3/.../private-profiles \
  --profile shared-owner --state-dir /data3/.../runner-state \
  --prompt-file /data3/.../task-prompt.txt --receipt-id real-task-1
```

`member-run` 先调用 Chat 的 `GET /api/me` 验证 token，从服务返回的 membership 取得
account/actor，再签发模型 principal/execution ticket 并执行 owner-local profile；
`--member`/`--account` 不用于成员登录，调用方不能自报成员身份。Chat 服务必须显式
loopback，且由受信操作员固定选择，拒绝 HTTP 重定向；token 文件必须 0600，内容不出现在输出/状态/证据。该本机 CLI 需操作员管理私有配置和签发材料，不是面向不受信调用者的任意 URL 登录服务。没有正常 Chat 登录时，
`principal-login`/`member-run` 返回 `CHAT_AUTH_REJECTED`/`CHAT_UNAVAILABLE`，不会
退回手工 `principal-issue`。

`run` 是 owner-local 适配器：先验证 execution ticket、当前成员/分享和预算，并在
SQLite 中原子 claim 唯一 ticket/task/receipt；再用显式 `--profile-dir/--profile`
匹配 ownerProfileId/ownerProviderId 后启动原生引擎；profile 中只
放 `${ANTHROPIC_AUTH_TOKEN}` 引用（或其它显式引用），凭据值只在本进程环境。
成功后自动把真实 usage 回执写入分享账本；失败只写 `failed` 审计、不扣预算。
`run` 输出只含 model、session、文本、usage 和 receipt，不返回 profile 路径、
endpoint、credentialEnv 或凭据。

## 4. 预算口径

- `tokens` 绝对预算：只计算已入账、状态为 `billed` 的 receipt 的
  `inputTokens + outputTokens`；缓存读取/写入不参与（沿用上游 member-budget）。
- `USD`/`CNY` 绝对预算：只计算 receipt 的 **reported actual cost**，且币种必须一致；
  估算值、缺失成本或未知币种不会当成零。已完成回执仍会入账（保存实际 token），
  但 `budget.available=false`；下一次 `select` 返回 `BUDGET_UNAVAILABLE`，不猜测成本。
- 上游 `ratio` 规则：按同一成员、同一分享、同一模型在窗口内的
  input+output token 占该成员全部模型 input+output 的百分比判断；达到或超过
  `maxPercent` 时阻止该模型的 **下一次 select**，已完成请求仍可 record（后付费），
  其他模型不受影响；无记录时允许首次请求，不可用账本 fail closed。
- 绝对预算在 `select` 前和 `record` 事务内都检查；ratio 在 `select` 检查、
  `record` 只入账。
- 窗口按 `windowDays` 个 UTC 自然日（今天及之前 N-1 天），`windowStart`/
  `windowEnd` 随结果返回；上游桌面使用本地时区，本席是自托管替代口径。
- 无记录时 used=0，允许首次请求；记录后 used 达到或超过 limit 时，下一次
  select/record 拒绝；100% 不是本绝对预算的特殊值（上限 0 才拒绝）。
- **准入与完成分离**：`select` 在预算/授权边界放行并签出 execution ticket；
  `record` 对真实完成回执**总是入账**（即使随后超预算、撤销或到期），返回
  `overBudget`/`late` 并保存实际用量；下一次 `select` 因 used 超限或撤权拒绝。
  已完成请求不能静默丢失，也不能被当作 0 计费。
- `record` 的 receipt 检查与插入在同一 `BEGIN IMMEDIATE` 事务中；并发回执
  不会互相覆盖，重复回执只扣一次。并发准入可能都在阈值前放行，但迟到回执
  会可靠入账并立即阻止后续请求。
- 失败回执（`status=failed` 或回执 `status/ok/success` 表示失败）只保存审计行，
  `billed=false`，不计入预算；重复失败回执幂等。

## 5. 回执、幂等与失败

- `record` 接受 `usage_ledger.py` 的原生结果/usage 字段；也可用直接参数。
- `receiptId` 是幂等键；同一 ID + 相同 facts 再导入返回 `duplicate=true`，
  不重复扣预算；同一 ID 不同 facts 返回 `RECEIPT_CONFLICT`。
- 有 `roundId` 时，同一分享/成员/模型/轮次的相同 facts 也去重；不同 facts
  冲突。
- 失败回执：只保存 `failed` 审计，不增加 used；撤销/到期后仍可记录失败审计，
  但 billed 回执被拒绝。
- SQLite 账本 `0600`，事务写入；重启后 `status`/`usage` 从同一文件恢复。
- 只保存 receipt ID、share/member/provider/model/engine、四类 token、成本、
  时间和状态；不保存密钥、消息、prompt、endpoint 或私有路径。
- 成员 `select`/`record`/`status`/`usage` 需要 `--principal`（认证器签发的
  短期 account token）或 `--execution-ticket`（select 签发的执行票据）；只有
  owner 本地 `--account <owner>` 可不带 member principal。调用者不能直接自报
  member account。auth key 只从显式 0600 文件读取，不进入状态/输出。

## 6. 远端执行帧契约（M05 准备）

`provider_sharing_remote.py` 定义了 owner-side 传输无关帧，供后续 device-link/WebRTC
适配；当前不实现网络传输：

```json
{
  "protocol": "provider-share-remote-v1", "version": 1, "action": "execute",
  "taskId": "<ticket taskId>", "ticket": "<execution ticket>", "model": "<ticket model>",
  "prompt": "<member task prompt>", "timeoutMs": 120000, "maxBudgetUsd": 0.2
}
```

- 帧只能重复 signed ticket 里的 task/model；不一致返回 `REMOTE_FRAME_INVALID`。
- `execute_frame` 复用同一原子 claim、owner profile 绑定和 ledger，返回 task/ticket/
  model/session/usage/receipt；不返回 credential、endpoint、profile 路径或 prompt。
- 同一帧/票据重放、并发、撤权在构造模型前拒绝；响应错误码稳定。
- 真实 device-link/WebRTC、跨主机认证、两台物理机连接由总控/后续适配层验证；本模块
  只提供已验证的 transport-free owner 合约。

## 7. 安全边界与未验项

- 本席已实际使用本机回环的已授权 DeepSeek 网关完成一次短合成任务
  （`run` → 原生 Claude Code），取得真实 usage 并写入分享账本；证据只保留
  脱敏 usage、模型、ticket 路由和哈希，不保留凭据/端点私有内容。
- **未验证真实跨主机推理、device-link/WebRTC、跨账号网络路径、Desktop 申请
  审批/GUI 和正式认证服务**。`principal-issue` 是合成认证器，真实部署必须替换
  为登录/认证服务；`run` 只证明 owner-local profile → 原生引擎 → 分享账本的
  本地闭环，不代表远端主机执行。
- 分享 route 是凭证无关的描述；调用方必须在本进程/适配层用 owner-local
  凭证执行，本模块不提供远端凭据转移或网络服务。
- 上游的 Desktop 实时准入 hook 未在本席实现；本席用 CLI 的 select/record
  边界表达同一安全目标。百分比 budget 规则已实现，但桌面实时拦截/恢复和
  recommendation UI 未验证。若共享核心聊天接口需要 profile/share 路由，
  须另行提交明确契约，不改其他席文件。
- 模型适配器只新增 Python 标准库依赖；正常 Chat 登录入口复用已发布 `selfhost/chat`
  的 `aiohttp==3.14.5`、`PyJWT==2.15.1`（requirements.txt，另 semantics 见
  `selfhost/chat/AUTH.md`），以及操作员提供的原生 Claude Code 二进制。Chat 二进制
  和真实凭据不随包分发。
- 安装/运行清单见 data3 evidence `t19-dependencies.json` 与
  `provider-sharing.example.json`；不发布、不推送。
