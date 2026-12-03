# 辅助模型链回退（M08 收口）

`auxiliary_models.py` 处理**用户显式配置的辅助模型链**，使用已经由
`model_metadata.build_selector_catalog()` 投影出的目录行和健康状态：

```json
[
  {"providerId": "local-a", "model": "model-a", "effort": "low"},
  {"providerId": "local-b", "model": "model-b"}
]
```

```sh
# 只解析路由/模型信息/健康
python selfhost/models/model_cli.py auxiliary --chain /data3/.../aux-chain.json \
  [--requested-effort low] [--health ...] [--disabled ...] [--prices ...]

# 通过显式 profile 真实 one-shot；第一个显式候选失败后继续下一个
python selfhost/models/model_cli.py auxiliary --execute --profile ID --state-dir DIR \
  --prompt-file FILE --chain /data3/.../aux-chain.json [--timeout 120] [--max-budget-usd 0.2]
```

- 严格按链顺序选择第一个存在、未停用/未阻塞、健康不是 `unavailable` 的候选；
- 缺失目录行、停用、健康不可用分别以 `missing`/`disabled`/`unavailable` 记录，继续下一个；
- 全部不可用返回 `AUXILIARY_CHAIN_UNAVAILABLE`，**不回退到默认模型或目录外模型**；
- 候选 schema、provider/model、effort 类型和值严格校验；非法输入返回稳定 JSON/异常码，
  不会把 `effort=[]` 漏成 TypeError，也不会接受 `invalid` 档位；
- 上下文窗口、最大输出、可用档位和健康状态随路由返回；同名模型按 provider:model 精确区分；
- 正常请求按声明的档位向下适配；one-shot 失败后的显式候选使用最低可用档位 `low`/`medium`，
  不发明 `minimal`，也不回退到未配置的默认付费模型；
- `model_cli auxiliary` 是原有模型 CLI 入口；`catalog/show` 提供模型信息与健康，`--execute`
  通过显式 profile 真正发起 one-shot，执行结果和尝试链可核对；
- 实际 gateway 证据：`t22-aux-live-final.log`，第一个候选在批准回环网关上返回
  `MODEL_UNAVAILABLE`，第二个显式 DeepSeek 候选成功（T22_AUX_OK，cost USD 0.00576，effort low）。
- 仍未验证：Desktop 设置页提示/冷却 UI、插件专属 UI、桌面交互；这些是 UI 缺口，不是本 CLI 链的合成替代。


## 正常安装/启动配置

`preview-release.py init --real` 的既有 `runner/model-settings.json` 是默认来源；`start`
会自动投影成 `runner/model-ui/` 下的私有 catalog/profile/chain，并把它传给浏览器首页的
`/models` 入口。需要同名来源、健康或多候选链时，操作员在同一 profile 写
`runner/model-ui.json`（0600，schemaVersion 1）：

```json
{
  "schemaVersion": 1,
  "providerId": "approved-gateway",
  "providerName": "Approved loopback model",
  "model": "<existing model id>",
  "allowedModels": ["<existing model id>"],
  "modelMatch": "exact",
  "providerModels": {"approved-gateway": [{"id": "<existing model id>",
    "name": "Approved", "contextWindow": 1000000, "maxOutput": 384000,
    "efforts": ["low", "high"], "defaultEffort": "high"}]},
  "chain": [{"providerId": "approved-gateway", "model": "<existing model id>"}],
  "prices": {"approved-gateway:<existing model id>": {"inputPerMtok": 1.25,
    "outputPerMtok": 2.5, "currency": "USD", "unit": "per_mtok"}},
  "requestedEffort": "high"
}
```

模型链由启动器固定传给页面；浏览器不能提交 provider/model/chain。页面和执行接口都要求
配对登录与同源请求；未授权请求 403。无 `model-ui.json` 且无合法 `model-settings.json` 时，
页面显示“尚未配置模型页”的明确引导，不执行任何付费模型。`model-ui` 只保存环境引用
`${ANTHROPIC_AUTH_TOKEN}`，不写真实凭据。页面价格列显示单位、币种和来源
（user-override / upstream-provider-catalog / unknown）；未知价格显示 unknown，不以执行后成本填 0。prices 通过同一正常启动配置传给 `catalog`/`auxiliary` 投影，不向浏览器泄露凭据。

原 Web `/models` 页（`selfhost/deploy/model-health.html`）由现有 `preview-ui-server.mjs` 提供，主页面头部有可见入口；只新增模型路由，不改 task-ui 的媒体/历史逻辑。它展示模型信息、规格来源、健康、显式链和失败回退；真实 Chromium 页验收见 `selfhost/tests/model_health_browser.mjs`。

打包依赖：`preview_package.py` 的 contract 5 将 `model-health.html`、`model-health-page.mjs`、`auxiliary_models.py` 列为新运行文件；contract 4 保留旧版必需文件集合，旧归档仍可安装/回滚。`preview-ui-server.mjs` 对可选 Host 群聊适配器使用惰性导入，缺少该外部资产时模型页仍可用，群聊路由明确返回 503。

测试：`selfhost/tests/model_preview_auxiliary.py`（10 项，合成目录/CLI/执行器）。
