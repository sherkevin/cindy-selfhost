# 辅助模型链回退（M08 收口）

`auxiliary_models.py` 只处理**用户显式配置的辅助模型链**，使用已经由
`model_metadata.build_selector_catalog()` 投影出的目录行和健康状态：

```json
[
  {"providerId": "local-a", "model": "model-a", "effort": "low"},
  {"providerId": "local-b", "model": "model-b"}
]
```

```sh
python selfhost/models/model_cli.py auxiliary --chain /data3/.../aux-chain.json \
  [--requested-effort low] [--health ...] [--disabled ...] [--prices ...]
```

- 严格按链顺序选择第一个存在、未停用/未阻塞、健康不是 `unavailable` 的候选；
- 缺失目录行、停用、健康不可用分别以 `missing`/`disabled`/`unavailable` 记录，继续下一个；
- 全部不可用返回 `AUXILIARY_CHAIN_UNAVAILABLE`，**不回退到默认模型或目录外模型**；
- 不读取凭证、不发起模型请求；实际 one-shot 调用仍由上层执行。
- 未验证：真实辅助模型 one-shot 调用、插件任务退回最低思考强度、Desktop 提示/冷却 UI。
  这些仍需要真实的已授权辅助模型/UI；本模块不伪造调用。

测试：`selfhost/tests/model_preview_auxiliary.py`（4 项，合成目录行/CLI）。
