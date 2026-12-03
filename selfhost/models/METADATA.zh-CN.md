# 模型元数据优先级与健康投影（M08）

本模块补齐自托管模型选择器需要的元数据层。它只做数据合并与投影，不发起请求、不读取凭证、不计算账单。

## 1. 先确认缺口

已有能力：

- `model_config.py`：固定 provider/preset 选型、环境引用配置、精确模型钉住、隔离环境。
- `native_claude.py` / `service.py` / `model_cli.py`：真实启动、续聊、provider 错误分类。
- `verify_model.py`：真实健康调用与工具/续聊验证。

原先缺少的、面向选择器的行为：

- 固定上游目录中 context/maxOutput/efforts/图片能力/价格等字段的分层合并；
- 用户显式覆盖 `model-catalog-overrides.json` 子集的优先级与来源；
- 同名供应商/同名模型的独立身份；
- 价格来源（上游参考价 / 用户覆盖 / 未知）与上下文来源；
- `available` / `unavailable` / `unknown` 健康状态和停用状态的诚实投影；
- 目录缺失/损坏时不伪造模型、上下文、价格或健康值。

新增 `model_metadata.py` 只补这些缺口；启动/配置路径不变。

## 2. 固定上游输入

只读以下固定提交中的公开文件：

- `packages/model-providers/catalog/providers.json`：preset 名称、模型列表、Claude Code 端点等。
- `packages/model-providers/catalog/provider-models.json`：provider 级模型资料与参考价格。

模型成员：provider 在 `provider-models.json` 中出现时以该目录的模型为准；否则回退到 preset 的模型列表。preset 资料只填补 provider 目录缺失的字段，来源标记为 `upstream-preset-catalog`。目录不可用/损坏时 `catalog.state = "unavailable"`，`models = []`，不猜模型。

身份固定为 `providerId:modelId`。显示名可重复：
- 两个供应商都可以叫 “Same Provider”；两个模型都可以叫 “Same Model”；
- 覆盖键只匹配 `providerId`，不按名称匹配；
- 同一模型 ID 在不同 provider 下是两行，互不合并；
- provider 目录内冲突的重复 model ID 会被跳过并记录 `duplicate-model-identity`。

## 3. 字段优先级

从低到高（字段缺省表示继承；`false`、`[]`、`null` 是显式值；数组整体替换）：

| 层 | 来源 | 例子 |
| --- | --- | --- |
| 1 | preset fallback | `upstream-preset-catalog` |
| 2 | 固定 provider 目录 | `upstream-provider-catalog` |
| 3 | 供应商接口观察（调用方提供） | `provider-observed` |
| 4 | 经核实的强制修正（必须带 reason） | `verified-force-override` |
| 5 | 用户 `baseModels` 公共补丁 | `user-override` |
| 6 | 用户 `patches[<provider>:<model>].base` | `user-override` |
| 7 | 用户 `patches[...].perAgent["claude-code"]` | `user-override` |

强制修正没有 `reason` 时整条忽略并记录 `force-missing-reason`；普通默认不能静默覆盖供应商观察值。

合并后：
- `efforts: []` → `defaultEffort = null`，来源 `derived-no-efforts`；
- `defaultEffort` 不在最终 `efforts` 内时下调到不高于原意图的最近档，不新增能力；
- `supportsImageInput: false` 且本层无 `modalities` 时，从已合并输入模态中移除 `image`。

每个输出字段都带来源。例如：

```json
{
  "contextWindow": 1000000,
  "contextWindowSource": "upstream-provider-catalog",
  "maxOutputTokens": 384000,
  "maxOutputTokensSource": "upstream-provider-catalog",
  "status": "unknown",
  "statusSource": "unknown",
  "price": { "inputPerMtok": 0.3, "outputPerMtok": 1.2, "currency": null, "unit": "per_mtok", "source": "upstream-provider-catalog" },
  "priceSource": "upstream-provider-catalog"
}
```

缺字段输出 `null` + 来源 `unknown`。不按名称、上下文或别的字段推算缺失值。若合并后 `maxOutputTokens > contextWindow`，保留两个已知值并记录 `context-limit-inconsistent`，不擅自截断或改写。

## 4. 用户覆盖（显式合成输入）

用户覆盖是独立显式文件，不在版本库、不包含凭证：

```json
{
  "version": 1,
  "baseModels": {
    "deepseek-flash": { "name": "我的显示名", "contextWindow": 1000000 }
  },
  "patches": {
    "deepseek:deepseek-flash": {
      "base": { "supportsImageInput": false },
      "perAgent": { "claude-code": { "defaultEffort": "high" } }
    }
  }
}
```

- `baseModels` 按公共 model id 全局应用。
- `patches` 键的 provider 段必须是 `encodeURIComponent(providerId)` 的规范形式；模型段保持原文。非规范键隔离（`invalid-key`），不是静默改写。
- 支持字段：`name`、`description`、`group`、`officialDocs`、`mode`、`modalities`、`contextWindow`、`maxOutput`/`maxOutputTokens`、`efforts`、`defaultEffort`、`supportsFastMode`、`supportsImageInput`、`supportsReasoning`、`supportsToolCalls`、`status`（`active`/`preview`/`deprecated`）。
- 未知字段、无效值、凭证样式字段（例如 `apiKey`）逐条隔离并记录错误，绝不进入输出；其余字段继续生效。
- patch 指向尚不存在的模型时保持 dormant（`overrides.dormant`），出现后再生效。
- 不支持 `additions`/`removedIds` 等成员变更；这些属于目录成员轴，不是本次 M08 元数据投影。

## 5. 价格、停用与健康

### 价格

- 固定 provider 目录的 `cost` 映射为 `inputPerMtok/outputPerMtok/cacheReadPerMtok/cacheWritePerMtok`，来源 `upstream-provider-catalog`。
- 目录没有声明币种时 `currency = null`，不擅自填 USD/CNY。
- 用户价格覆盖使用单独文件（对应原版独立价格轴，而不是模型元数据 override）：

```json
{ "schemaVersion": 1, "prices": { "deepseek:deepseek-flash": { "inputPerMtok": 0.3, "outputPerMtok": 1.2, "currency": "USD", "unit": "per_mtok" } } }
```

- 用户价格必须给出合法 input/output；缺失、负数、NaN 会被隔离。没有价格时 `price = null`、`priceSource = "unknown"`。这里只做参考价投影，不产生任何实际计费。

### 停用（独立轴）

```json
{ "disabledModels": { "deepseek:deepseek-v4-pro": true }, "disabledProviders": { "some-provider": true } }
```

停用不影响已观测健康值；输出 `disabled = true`、`selectable = false`，`blockedReason = disabled-model` 或 `disabled-provider`。退役状态 `retired` 同样不可选；`preview`/`deprecated` 仍可选（除非健康不可用）。

### 健康

健康由调用方提供观测文件，本模块不主动探测：

```json
{ "schemaVersion": 1, "observations": { "deepseek:deepseek-flash": { "state": "available", "checkedAt": "2026-12-02T00:00:00Z", "httpStatus": 200 } } }
```

- `state` 只接受 `available` / `unavailable` / `unknown`；数组/对象等非字符串直接拒绝该观测行，其他行继续。
- 展示用原因**不复制供应商原文**。输入 `reason`（兼容）或 `category` 只接受 allowlist；输出固定为 `category` + `description`：
  - `unobserved` / “No health observation was supplied.”（无观测）
  - `available` / “The model responded successfully.”
  - `auth_rejected` / “The provider rejected the configured credential.”
  - `model_unavailable` / “The provider did not offer the configured model.”
  - `endpoint_missing` / “The provider endpoint is not configured.”
  - `endpoint_unreachable` / “The provider endpoint could not be reached.”
  - `provider_unavailable` / “The provider reported a temporary service problem.”
  - `rate_limited` / “The provider rate limit was reached.”
  - `timeout` / “The provider did not answer before the deadline.”
  - `request_failed` / “The provider request failed.”
  - `empty_response` / “The provider returned an empty response.”
  - `invalid_request` / “The provider rejected the request configuration.”
  - `budget_exceeded` / “The verification budget was exhausted.”
  - `unspecified` / “No specific category was supplied.”
- 兼容别名（例如 `auth`、`not_authenticated`、`api_key_missing`）映射为 allowlist token；未知/任意字符串得到 `unspecified` + 短警告 `health-category-rejected`，原文不进入输出。
- 没有观测：`state = "unknown"`、`reason = null`、`category = "unobserved"`、固定 description、`checkedAt/httpStatus = null`、`source = "none"`，不伪造时间或成功。
- `unavailable`：`reason = category`，`selectable = false`、`blockedReason = health-unavailable`；`unknown` 健康仍可选（未知不是不可用）。
- `checkedAt` 只接受 ISO-8601 UTC/带偏移时间戳；任意其它字符串或对象/数组会丢弃该字段并记录短警告。
- 观测中的未知字段只记录 `fieldHash`（以及固定短消息），不复制字段值；`httpStatus` 必须是 100–599 的整数。
- 警告结构固定为 `{"code","message","severity":"warning"}`，可选安全 `key` 或 `keyHash`/`fieldHash`；消息截断到 300 字符，数组/对象/供应商诊断不会进入警告或投影。例如：

```json
{ "code": "health-category-rejected", "message": "health category is not allowlisted", "severity": "warning", "key": "deepseek:deepseek-flash", "field": "reason" }
```

- 可选 provider 输入（`observed_metadata`、`force_overrides`、health/disabled/price 行）中数组或对象出现在 enum/scalar 槽位时：字段级错误被隔离；无法解释的 state 行被拒绝；其它行继续输出。顶层 feed 形状错误也只产生 `invalid-optional-input` 警告并保留目录行。

## 6. CLI

```sh
python selfhost/models/model_cli.py catalog
python selfhost/models/model_cli.py catalog --provider deepseek
python selfhost/models/model_cli.py catalog \
  --overrides /data3/.../metadata-overrides.json \
  --health /data3/.../health.json \
  --disabled /data3/.../disabled.json \
  --prices /data3/.../prices.json
```

- 默认读取固定上游目录；`--catalog`/`--provider-models` 可替换为显式文件（测试用）。
- 显式 override/health/disabled/prices 文件不存在或格式非法：退出码 2 + JSON 错误。
- 固定目录缺失/损坏：正常退出 0，`catalog.state = "unavailable"`，不生成模型行。
- 不读取 `ANTHROPIC_*` 环境变量，不读取私有 profile/config，不调用模型。
- 无凭证或端点字段：输出中只有模型身份、元数据、来源、价格参考、停用与健康状态。

## 7. 关键输出

```json
{
  "schemaVersion": 1,
  "engine": "claude-code",
  "catalog": {
    "state": "available",
    "providerModels": { "state": "available", "schemaVersion": 1, "generatedAt": "..." },
    "presets": { "state": "available" },
    "warnings": []
  },
  "overrides": { "applied": 1, "dormant": 0, "errors": [] },
  "prices": { "applied": 0, "errors": [] },
  "health": { "counts": { "available": 1, "unavailable": 0, "unknown": 3 }, "provided": 1, "errors": [] },
  "disabled": { "models": 0, "providers": 0, "errors": [] },
  "models": [
    {
      "identity": "deepseek:deepseek-flash",
      "providerId": "deepseek", "providerName": "DeepSeek",
      "modelId": "deepseek-flash", "name": "DeepSeek V4.1 Flash", "displayName": "DeepSeek V4.1 Flash",
      "status": "unknown", "contextWindow": 1000000, "contextWindowSource": "upstream-provider-catalog",
      "maxOutputTokens": 384000, "priceSource": "upstream-provider-catalog",
      "disabled": false, "selectable": true, "blockedReason": null,
      "health": {
        "state": "unknown",
        "reason": null,
        "category": "unobserved",
        "description": "No health observation was supplied.",
        "checkedAt": null,
        "httpStatus": null,
        "source": "none"
      }
    }
  ]
}
```

## 8. 测试与边界

```sh
CINDY_MODEL_PREVIEW_TMP=<data3-tmp> python selfhost/tests/model_preview_metadata.py -v
```

覆盖：层优先级、force 原因、用户 base/patch/perAgent、显式空值和 false、无效 override/价格/健康隔离、同名 provider 身份、provider filter、目录缺失/回退、固定 deepseek 目录值、价格来源、停用/健康/未知、CLI 显式输入与无凭证输出。

未覆盖/刻意不做：
- 辅助模型链的回退与适配动作由 `auxiliary_models.py` 在投影后的目录行上执行（见 `AUXILIARY-MODELS.zh-CN.md`）；选择器投影本身仍只提供字段、健康与停用状态；
- 不新增/删除目录成员，不把用户 patch 当成成员资格；
- 不做真实 billing、余额、账号或网络探测；
- 不读取 `~/.config/cindy/models` 或其它私有配置；所有输入由调用方显式提供。
