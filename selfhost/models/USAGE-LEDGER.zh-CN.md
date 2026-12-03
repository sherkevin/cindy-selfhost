# 任务执行回执的模型用量与成本账本（S08）

本模块把真实格式的任务执行回执落到本地可查询账本。它复用 Cindy v0.1.150
固定基线中的字段，而不是另造模型注册表或任务面板：

- 上游字段来源：
  - `apps/desktop/src/shared/turnUsageDetails.ts`：`inputTokens`、`outputTokens`、
    `cacheReadTokens`、`cacheCreateTokens`、`totalTokens`、`perModelTokens`、
    `perModelCost`、`model`、`billingSource`；
  - `apps/desktop/src/shared/regionalMoney.ts`：`amount`、`currency`、`kind`
    （`actual-cost` / `value-estimate`）、`approximate`；
  - `apps/desktop/src/main/usage/turnCostCalculator.ts`：`TurnTokenDeltas` 与
    `perModelCost` 的分模型口径；
  - `apps/desktop/drizzle/0154_daily_token_attribution.sql`：`day`、`provider`、
    `billing_source`、`model`、`harness`、四类 token；
  - `scripts/export-token-usage.py` 与 `docs/token-usage-attribution.md`：四类 token
    不重复相加、远程控制端不重复记账、缺失不记为零的公开口径；
  - `packages/maker-shared/src/usageCostDetails.ts`：按币种/渠道/估算类型分组的
    `UsageCostRow` 语义。
- 本实现是 Python 标准库的收据级账本，不复制 Electron/React 面板，不新增依赖；
  固定目录和价格覆盖继续由 `selfhost/models/model_metadata.py` 的
  `load_prices`/`PRICE_FIELDS` 解析。

## 1. 输入回执

支持三种普通入口：

1. `model_cli.py start/resume/launch/restart` 的完整 JSON 输出（含 `result.modelUsage`、
   `result.total_cost_usd`，以及原生引擎新增的脱敏 `result.usage` token 字段）；
2. Claude Code 原生结果对象（`modelUsage`、`total_cost_usd`、`usage`）；
3. 任务执行端已经整理好的 S08 回执对象，推荐包含：

```json
{
  "receiptId": "task-round-id",
  "accountId": "synthetic-account-a",
  "partnerId": "synthetic-partner-a",
  "projectId": "synthetic-project-a",
  "taskId": "synthetic-task-a",
  "roundId": "round-1",
  "engine": "claude-code",
  "providerId": "deepseek",
  "billingSource": "provider",
  "model": "deepseek-flash",
  "at": "2026-12-02T10:00:00Z",
  "modelUsage": {
    "deepseek-flash": {
      "inputTokens": 1200,
      "outputTokens": 240,
      "cacheReadInputTokens": 300,
      "cacheCreationInputTokens": 40,
      "costUSD": 0.00042
    }
  },
  "turnUsageDetails": {
    "inputTokens": 1200,
    "outputTokens": 240,
    "cacheReadTokens": 300,
    "cacheCreateTokens": 40,
    "totalTokens": 1780,
    "perModelTokens": [
      {"model": "deepseek-flash", "inputTokens": 1200, "outputTokens": 240,
       "cacheReadTokens": 300, "cacheCreateTokens": 40}
    ]
  }
}
```

同一份真实格式示例在 `usage-receipt.example.json`（数值全部是合成值）。
`accountId`、`projectId`、`taskId` 必须有；`partnerId`、`roundId` 可选。
`engine` 支持 `claude-code`、`codex`、`pi`、`auxiliary`、`unknown`；`harness`/`agent`
只是别名。`billingSource` 支持 `subscription`、`cindy-ai`、`provider`、
`platform-gift`、`unknown`；`gift`/`free`/`gateway`/`api` 会归一化。

也接受 JSONL（每行一个回执）或 `{"receipts":[...]}` 批量文件。原生结果缺少的
账号/项目/任务/轮次可用 `import` 的 `--account/--project/--task/--round` 等显式参数
补齐；回执自身字段优先。

### 不接受/不写入的内容

只读取上表字段。`messages`、`prompt`、`content`、`credential`、`token`、`apiKey`、
`authorization`、`baseUrl`、`endpoint`、`workspace`、`path` 等字段不进入账本；账本
只记录 `redactedFieldCount` 和 `sensitive-fields-ignored` 警告。回执文件路径也不会写进
数据库。输出和日志只包含脱敏 ID、模型、金额和状态。

## 2. 价格与金额

回执自身也可以带 `price`/`pricing` 块（同一四项费率形状）；它只在没有显式
`--price` 命中时作为 `receipt-price` 快照使用，不读取端点。价格文件沿用 M08 的
`prices.example.json` 格式（`schemaVersion:1`、`prices` 键为
`providerId:modelId`，四项 `*PerMtok`，可选 `currency: "USD"|"CNY"`）。只需输入/输出价
时，缓存 token 为 0 仍可计价；缓存 token 非零但缺少缓存价时金额为 `null`，不按 0
计价。没有价格时不计算，显示 `missing-price`；价格存在但没有币种时显示
`missing-currency`。价格只在导入时读取一次，并把当时的费率快照写入该回执：

- 历史回执的 `pricing` 不会因后来价格文件变化而改写；
- 新回执使用新价格；
- `prices` 命令列出每个价格快照的来源、首次/最后导入时间和回执数，可解释新旧账单；
- 同一 `receiptId` 在价格调整后再次导入仍是幂等重复，保留原快照。

金额使用上游 `RegionalMoney` 形状：

```json
{"amount": 0.00042, "currency": "USD", "kind": "actual-cost", "approximate": false}
```

估算价来自参考价，固定为 `kind: "value-estimate"`、`approximate: true`；供应商
实际报告的成本（`turnCost`/`total_cost_usd`/`modelUsage.costUSD`）为
`actual-cost`。未知成本不写 0；汇总按 `(currency, kind)` 分开，不跨币种合计。
订阅/赠送来源分别显示 `subscription-value`/`subscription-no-price` 或
`platform-gift-value`/`platform-gift-no-price`。

## 3. 存储、幂等与重启

- 账本是一个显式路径的 SQLite 文件，创建为 `0600`，父目录 `0700`；事务写入，
  没有网络或第三方服务。
- `receiptId` 是幂等键。同一 ID + 同一执行事实再次导入返回 `duplicates: 1`，
  不改账本；同一 ID 内容不同返回 `RECEIPT_CONFLICT`，整个导入回滚。
- 有 `roundId` 时，`(account, project, task, round, engine, provider, model)` 也是
  逻辑唯一键；同一轮换一个回执 ID 且事实相同会作为重复回执忽略，事实不同则返回
  `RECEIPT_CONFLICT`，避免重复记账。两个用户、两个
  引擎、两个任务/轮次可以并存。
- 同一进程外并发导入由 SQLite 事务和唯一键串行化；重复回调只落一条。
- 新进程打开同一文件即可 `list/show/summary`；回执明细逐条保存（账号、伙伴、
  项目、任务、轮次、引擎、模型、币种、价格快照、警告），不依赖内存。
- 缺失 token 在库中为 `NULL`，不是 0；汇总同时给 `tokenStatus` 计数，说明覆盖范围。

## 4. 产品用量/价格面板

现有 preview Web 主页面有“用量与价格”入口（`/usage`），由 `usage-price.html` 和
`usage_ledger_cli.py` 复用同一账本。页面逐行显示 receipt/设备实例（partnerId）、
任务/轮次、账号/引擎/模型、四类 token、成本和价格来源；汇总按 `(currency, kind)`
分开，不跨币种合计；价格页显示快照来源。固定用量回执通过页面导入，同一
receiptId/round 重复导入显示 duplicates，不重记；重开页面读取同一 SQLite 账本。
设备实例用隔离的 partnerId 表示（不是物理双机），面板不宣称真实跨设备或多引擎。

## 4. CLI

```sh
# 导入一个真实格式的回执（数值合成）；--price 可省略
python selfhost/models/usage_ledger_cli.py import \
  --ledger /data3/.../usage-ledger.sqlite \
  --receipt /data3/.../usage-receipt.json \
  --price /data3/.../prices.json

# 原生 model_cli 输出没有账号/项目/任务时，用显式参数补齐
python selfhost/models/usage_ledger_cli.py import \
  --ledger /data3/.../usage-ledger.sqlite --receipt /data3/.../service-result.json \
  --price /data3/.../prices.json \
  --account acct-a --partner bot-a --project proj-a --task task-1 --round round-1

# 按账号/伙伴/项目/任务/模型/引擎/币种查看明细
python selfhost/models/usage_ledger_cli.py list --ledger /data3/.../usage-ledger.sqlite \
  --account acct-a --project proj-a --task task-1 --model deepseek-flash --currency USD
python selfhost/models/usage_ledger_cli.py show --ledger /data3/.../usage-ledger.sqlite \
  --receipt-id synthetic-receipt-0001

# 汇总：账号/伙伴/项目/任务/模型/引擎分组，成本按币种和估算类型分开
python selfhost/models/usage_ledger_cli.py summary --ledger /data3/.../usage-ledger.sqlite \
  --account acct-a
python selfhost/models/usage_ledger_cli.py prices --ledger /data3/.../usage-ledger.sqlite
```

输出是稳定 JSON；配置/格式错误退出码 2，I/O 错误退出码 1。`--dry-run` 只校验和
规范化，不创建账本。CLI 不读取环境变量、凭证、默认 profile 或模型端点。

## 5. 字段与状态

- `usage`：四项 token + `totalTokens`（只有四项都已知才是精确合计）；
  `status` 为 `exact` / `partial` / `missing`；缺失字段是 `null`。
- `models`：每个模型自己的四项 token、引擎、供应商、计费来源、成本/估算价/价格快照。
  多模型未给分模型明细时保留顶层事实并加 `multi-model-without-breakdown` 警告。
- `cost`：可用的报告成本；无报告时若只有一个估算币种则为估算成本，否则 `null`。
  `reportedCost` 只含供应商/执行端实际报告的成本；`estimatedCosts` 是按币种分开的
  参考价估算。
- `costStatus`：`reported`、`estimated`、`missing-price`、`missing-tokens`、
  `missing-currency`、`subscription-value`、`subscription-no-price`、
  `platform-gift-value`、`platform-gift-no-price`。
- `warnings`：稳定 token（错误字段名、价格文件问题、忽略敏感字段、价格缓存价缺失等），
  不含回执原文。
- `summary.totals.costs`：每项带 `currency` 和 `kind`；不同币种不会相加。未知金额计入
  `unknownCostReceipts`/`costState`，不计为 0。

## 6. 与现有运行器的关系

`selfhost/runner/preview_agent.py` 现有 JSONL 回执记录任务/角色/会话状态，但
`native_turn` 当前没有把 `modelUsage`/`total_cost_usd` 暴露到事件中；本模块不对该
运行器做侵入式改动。可用两种不丢失用量事实的入口：

1. 直接导入 `selfhost/models/model_cli.py start/resume/launch/restart` 的完整结果
   （含 `result.modelUsage` 与 `result.total_cost_usd`）；
2. 任务执行适配层把原生结果的四项 token/成本按本节字段写成回执，再导入。

这也是本次未验证项：没有真实付费模型、真实推理或公网，不声称 `preview_agent`
已经自动产出 S08 回执；只验证了原生 `model_cli` 结果形状和合成回执。

## 7. 已复用与新增差异

| 项 | 说明 |
| --- | --- |
| `packages/model-providers` | Apache-2.0；模型 ID/价格参考字段和目录语义复用其公开形状，没有新增依赖。 |
| `packages/maker-shared/src/usageCostDetails.ts` | Apache-2.0；按币种/渠道/估算类型分组语义。本实现用 Python 投影，不复制 TS 运行时代码。 |
| `apps/desktop/src/shared/turnUsageDetails.ts` | 上游 task cost/usage 面板的 token/成本/分模型字段；本实现以同名 JSON 字段落库。 |
| `apps/desktop/drizzle/0154_daily_token_attribution.sql` | 日维度字段 `day/provider/billing_source/model/harness`；本账本保存这些维度，汇总可按模型/引擎/日过滤。 |
| `selfhost/models/model_metadata.py` | 复用 `load_prices`、`PRICE_FIELDS`、价格覆盖格式；不复制价格目录。 |
| 新增 | `usage_ledger.py`、`usage_ledger_cli.py`、SQLite schema、回执级幂等/查询和本手册；无新第三方包或锁文件变更。 |

## 8. 边界

- 只做回执级账本，不做真实付款、余额扣减、发票或供应商账单对账；没有真实模型调用。
- 不做 GUI/renderer、桌面任务历史面板、账号池、跨设备同步或远程控制端去重；本模块
  只提供 CLI/JSON。跨设备复制同一回执必须沿用同一 `receiptId` 或 `roundId` 才会去重。
- 不验证真实供应商报告的完整性、网络代理、Windows/macOS 或真实用户私有记录；测试
  全部是合成回执、合成价格和本地临时目录。
- 价格目录若只有参考价而币种未知，账本不会猜测币种；请提供显式价格覆盖文件。
