# 显式模型组与可解释来源切换（M02 发布候选）

本模块实现固定 v0.1.150 模型组规则中的一个可独立验收子集，并作为操作员可长期使用的
产品 CLI 交付：

- 用户显式创建一个组，组里只列出**明确允许**的来源（引擎、供应商连接、模型、思考档）；
  不做目录自动合成、不发现组外成员；
- 选法是 `order`：第一个可用来源；当前来源仍可用时留在原来源（避免无谓丢提示缓存）；
- 配额耗尽时，只有 `autoSwitch: true` 的组会自动换到组内下一个允许来源；否则只返回
  “可换到 X”的提议，不写新绑定；
- 任何情况下都不会回退到组外模型、默认供应商或默认付费模型；
- 每个提交轮次记录理由、来源、模型与思考档；同一事件只结算一次；状态在重启后恢复；
- 旧版绑定、旧来源重名和旧额度键都有明确迁移路径，不能静默换引擎/端点或把已耗尽的
  来源当成可用。

上游依据：`docs/product-rules/model-groups.md`（选法、接替、提议、记录、每个任务绑定）与
`apps/desktop/src/main/model-groups/{pick,resolver,store,sessionBindings,decisionLog,switchOffer}.ts`。
上游由 Desktop/账号池/供应商组/调度器驱动；本模块不复制调度器、账号池、跨设备同步或 GUI。

## 1. 输入配置

```json
{
  "schemaVersion": 1,
  "localConfig": "/data3/.../local-endpoints.json",
  "groups": [
    {
      "id": "preview-order",
      "name": "Two explicit local sources",
      "strategy": "order",
      "autoSwitch": true,
      "effort": "high",
      "sources": [
        {
          "id": "source-a",
          "engine": "claude-code",
          "providerId": "local-a",
          "localEndpointId": "local-a",
          "model": "qwen2.5:7b",
          "effort": "high",
          "efforts": ["low", "high"],
          "credentialEnv": "SYNTHETIC_A"
        },
        {
          "id": "source-b",
          "engine": "claude-code",
          "providerId": "local-b",
          "localEndpointId": "local-b",
          "model": "llama3.2:3b",
          "efforts": ["low", "high"],
          "credentialEnv": "SYNTHETIC_B"
        }
      ]
    }
  ]
}
```

- `localConfig` 是显式传入的 M04 本地 endpoint 配置（loopback、显式端口、无凭证）。相对路径按组配置文件目录解析。不会读取默认/真实私有配置。
- 配置文件最多 8 个组、每组最多 8 个来源；服务/`validate` 要求每个组至少有 1 个来源。
  `group-set` 可以先建一个空草稿组，再逐个 `source-set`（编辑期间的草稿可暂时为空）；
  **删除最后一个来源会被 `GROUP_LAST_SOURCE` 拒绝**（要删除整个组请明确手工移除该组，
  CLI 不提供隐式删空）。把配置改成空组后 `validate`/`resolve` 返回
  `GROUP_CONFIG_INVALID`，不会静默变成 `unavailable`。
- 第 9 个来源返回 `GROUP_SOURCE_LIMIT`，第 9 个组返回 `GROUP_LIMIT`；被拒绝时旧配置
  按字节完整保留，其它组仍可读取/解析。
- 组 id 唯一；来源 id 必须在**所有组之间全局唯一**，因为额度文件按 source id 索引。
  跨组重名会被 `DUPLICATE_SOURCE_ID` 拒绝；用 `migrate-source-ids` 一次性迁移。
- `strategy` 只接受 `order`；其它值返回 `UNSUPPORTED_STRATEGY`，不静默当作默认策略。
- `autoSwitch` 缺省 **false**（安全默认，与上游默认 true 不同；必须由用户明确开启才会自动换来源）。
- `effort` 可选；请求中的 `effort` 优先，其次组 `effort`，最后来源 `effort`。来源 `efforts` 列出它接受的档位；不支持时该来源被跳过（`effort_unsupported`）。
- `credentialEnv` 只是环境变量**名字**；是否存在由独立 presence 文件提供，模块从不读取或存储值。缺省表示该来源不需要凭证。
- `off` 可选，跳过该来源但保留配置。
- 来源模型必须是该来源 M04 发现结果里的精确 id；组外模型/额外发现模型永远不会被选中。
- 配置文件读取上限 256 KiB；整体写入前会重新校验所有组、来源、endpoint 引用和全局
  source id 唯一性，再原子替换。因此一次失败的编辑不会留下半份无效配置。

## 2. 合成配额、迁移与凭据存在性

配额输入（只用于合成/受控测试或由上层安全提供）：

```json
{ "schemaVersion": 1, "sources": { "source-a": { "state": "exhausted", "resetAtMs": null }, "source-b": { "state": "available" } } }
```

- `state`: `available` / `exhausted` / `unknown`；`unknown` 不当成用完。
- `exhausted` 且 `resetAtMs <= now` 视为已重置可用；`resetAtMs` 为空表示仍不可用。
- 配额/凭据文件读取上限 256 KiB；`quota-set` 写入前检查序列化大小，超限返回
  `GROUP_QUOTA_CAPACITY`，旧文件保留。
- 旧版来源重名和旧额度键必须一起迁移。支持命令：

```sh
# 一次性改名所有重名来源，并把旧额度键按同一状态复制到每个新键
python selfhost/models/model_groups_cli.py migrate-source-ids \
  --config /data3/.../groups.json --quota /data3/.../quota.json \
  --rename one:primary=one-primary --rename two:primary=two-primary

# 单行改名/删除（例如迁移后清理无主旧键）
python selfhost/models/model_groups_cli.py quota-rename \
  --quota /data3/.../quota.json --from old-source --to new-source
python selfhost/models/model_groups_cli.py quota-remove \
  --quota /data3/.../quota.json --source old-source
```

- `migrate-source-ids` 读取旧版原始文档（旧重名配置本身是无效配置），在内存中应用全部
  `--rename`，整体校验通过后才原子替换配置；额度也一起校验/替换。一个重名来源只要还有
  任一组未列入 `--rename`，返回 `SOURCE_MIGRATION_INCOMPLETE`，配置文件不变。
- 旧共享额度键被拆到多个新键时，旧状态（包括 `exhausted`）会复制到每个新键；因此已耗尽
  的旧来源在迁移后仍然是 `unavailable`，不会默默变成可用。
- 只改来源 id、没有迁移额度时，解析会返回 `QUOTA_MIGRATION_INCOMPLETE`（旧键无主且新
  来源没有额度行）。操作员必须为每个新来源 `quota-set`，或迁移/删除旧键；覆盖全部配置
  来源后，残留的旧键会被安全忽略。
- 凭据 presence：

```json
{ "schemaVersion": 1, "present": ["SYNTHETIC_A", "SYNTHETIC_B"] }
```

只接受 allowlist 环境变量名，不允许值或任意键；不在列表中的来源记为 `credential_missing`。

## 3. 选路语义

`resolve` 每次为一个 `sessionId` 和一个幂等 `eventId` 执行：

1. 按组内顺序检查来源：`off` → 缺凭据 → 思考档不支持 → 配额耗尽 → M04 endpoint 不可用 → 模型不在发现结果。
2. 若有当前绑定且来源仍可用（且请求模型一致），留在当前来源；理由 `current_source_usable`。
3. 用户显式请求组内另一个模型：立即选择该模型的第一个可用来源，理由 `user_selected_model`（这是用户明确选择，不是自动回退）。
4. 首次选择或当前绑定不可用：
   - 绑定来源被从组里删除、或配置被改成不同引擎/供应商/端点/模型/档位时，仍视为“有绑定但已失效”，**不能当作新会话**：`autoSwitch: false` 只返回提议并保留旧绑定（`binding_source_removed` / `binding_source_changed`）；`autoSwitch: true` 才自动换到组内可用来源；
   - `autoSwitch: true` 且组内还有可用来源 → 自动切换到第一个可用来源；理由 `auto_switch_limited`（配额）或 `auto_switch_unavailable`；
   - `autoSwitch: false` 且还有可用来源 → 返回 `outcome: "offer"`，只提出目标来源/模型/档位，不改变绑定；理由 `switch_offer_limited` / `switch_offer_unavailable`；
   - 没有可用来源 → `outcome: "unavailable"`，`reason: "no_usable_source"`，`selection: null`，绝不选择组外/默认模型。
5. 结果 `trace` 列出每个组内来源的 `picked` / `standby` / `skipped` 及上游兼容的 `why`（`order`/`only`/`standby`/`off`/`limited`/`unavailable`），并附加本模块的 `reason`（`source_off`、`credential_missing`、`effort_unsupported`、`quota_exhausted`、`endpoint_unavailable`、`model_unavailable`）和安全配额信息。

显式请求组外模型返回 `MODEL_NOT_ALLOWED`；非法思考档返回 `EFFORT_NOT_ALLOWED`。这些错误不写状态。

## 4. 提议应用

`outcome: "offer"` 不自动生效。用户/GUI 明确调用 `apply-offer` 并带 offer id 才把绑定换到目标来源：

- offer 固定保存目标来源的引擎、供应商连接、local endpoint identity（含 baseUrl/modelsPath/chatPath 指纹）、模型、思考档和 source fingerprint；应用时必须逐项与当前配置一致；
- 只允许当前组内、当前绑定仍匹配 `fromSourceId`（绑定来源若已被删除则允许用户明确确认到目标来源）、目标仍可用且仍允许的 offer；
- 目标来源或原绑定来源在提议后发生任何相关配置变更时返回 `OFFER_STALE`，必须重新 `resolve` 生成新提议再确认；
- 不允许时返回 `OFFER_STALE`；旧版没有 source fingerprint 的 offer 也返回 `OFFER_STALE`，必须重新生成；
- 应用后记为 `user_applied_offer`；同一 event id 重放幂等；offer 使用后再次应用（新 event）返回 stale。

## 5. 决策记录、重启与事件幂等

私有状态文件（`0600`，原子写）按 session 保存：

```json
{
  "schemaVersion": 1,
  "sessions": {
    "session-1": {
      "groupId": "preview-order",
      "binding": { "sourceId": "source-a", "engine": "claude-code", "providerId": "local-a", "localEndpointId": "local-a", "model": "qwen2.5:7b", "effort": "high", "sourceFingerprint": "...", "eventId": "event-1", "at": "..." },
      "decisions": [
        { "eventId": "event-1", "sessionId": "session-1", "groupId": "preview-order", "groupName": "...", "outcome": "routed", "reason": "first_usable", "sourceId": "source-a", "model": "qwen2.5:7b", "effort": "high", "quota": null }
      ],
      "events": { "event-1": { "fingerprint": "...", "result": { "...": "..." } } },
      "settled": { "event-1": "..." },
      "offers": {}
    }
  }
}
```

- 每个提交轮次记录事件 id、组、理由、结果、来源、模型、思考档和配额状态；不记录消息、任务标题、账号、endpoint URL、credentialEnv 值或凭证。
- 决策每 session 最多 50 条，完整事件结果缓存 256 条；另保留最多 4096 个紧凑
  `settled` 事件 id→请求指纹标记。因此经过 256 个其他事件后，原事件仍能被识别为已结算，
  不会追加第二条决定。超过 4096 个标记时写入返回 `GROUP_STATE_CAPACITY`，而不是静默
  忘记结算；可用新 session 或显式归档迁移。
- 在事件结果已从缓存淘汰、但 `settled` 标记仍在时，重放返回可解释的保守结果：
  `outcome: "settled"`、`reason: "event_already_settled"`、`idempotent: true`、
  `recorded: false`、`historyEvicted: true`，不新增决策，也不猜测原结果。
- 旧版状态没有 `settled` 时，会从现存 `events` 的请求指纹和 `decisions` 的事件 id 回填；
  只有决策记录能证明“该事件已结算”、不能证明原请求的，用 `legacy-settled` 保守标记，
  重放不会再记账。更早且状态里完全没有记录的事件无法证明；先用
  `state-mark-settled` 显式导入其事件 id（默认 `legacy-settled` 保守标记），再重放，不能
  默默重记。未知旧事件返回 `LEGACY_EVENT_UNKNOWN`，状态文件保持原样。
- 同一 event id + 同一请求（组、请求模型、请求档位）重放返回原结果并标记 `idempotent: true`，不新增决策/不再次切换；同一 event id 但请求不同返回 `EVENT_CONFLICT`。
- 同一事件并发（多进程/多线程）由状态文件旁 `.state.json.lock` 的 `flock` 串行化；只有一个
  调用 `recorded: true`，其余返回 `idempotent: true`。
- 状态文件最多接收 100 个会话，每个会话最多 4096 个结算标记。达到上限后，旧事件仍可重放；为新业务使用新状态文件，保留原文件供历史查询。写入超过 1 MiB 时优先缩减结果缓存和决策明细，保留所有会话、绑定、待确认提议及已知结算标记。仍放不下就返回 `GROUP_STATE_CAPACITY`，旧文件保持可读。升级时可读取不超过 8 MiB 的旧文件。
- 旧状态使用新事件前，先执行 `python3 selfhost/models/model_groups_cli.py state-migrate-events --state "$STATE"`，保存输出的 `newEventPrefix`。重复执行返回相同前缀。新产生的 resolve 和 apply-offer 事件都用此前缀加原业务 ID，重试保持同一完整 ID。已结算的旧事件沿用旧 ID，禁止为旧事件补前缀重试；缺少原记录但另有结算凭据时使用 `state-mark-settled`。新建的状态文件可直接使用自己的事件 ID。
- 旧版绑定只保存来源 ID、模型、档位、事件 ID 和时间。旧事件和决策另存有引擎和供应商，但没有端点地址、路径或来源指纹。`events.*.fingerprint` 用于识别相同请求，不能证明来源配置相同。重放旧事件仍返回当时的选择。
- 升级后处理新事件时，如果旧绑定缺少 `sourceFingerprint`，即使来源 ID、模型、引擎和供应商仍相同，也需要核实当前路由。关闭自动切换时，`resolve` 提议组内第一个可用来源（原来源仍存在且模型相同时，提议理由为 `binding_source_unverified`），保留旧绑定。确认该提议后写入完整路由和指纹，后续轮次可继续使用。已启用自动切换，或显式选择另一个允许的模型时，沿用第 3 节的规则。组内没有可用来源时保留旧绑定。
- 状态损坏返回 `GROUP_STATE_INVALID`，不静默清空。

## 6. CLI

```sh
# 用一个显式 M04 local endpoint 文件开始（可随后用 CLI 建组）
python selfhost/models/model_groups_cli.py init \
  --config /data3/.../model-groups.json --local-config /data3/.../local-endpoints.json

# 建两个组，设置思考档和自动/提议模式
python selfhost/models/model_groups_cli.py group-set --config /data3/.../model-groups.json \
  --id group-a --name 'Group A' --effort high --auto-switch
python selfhost/models/model_groups_cli.py group-set --config /data3/.../model-groups.json \
  --id group-b --name 'Group B' --effort low --no-auto-switch

# 给每个组添加两个显式允许来源
python selfhost/models/model_groups_cli.py source-set --config /data3/.../model-groups.json \
  --group group-a --id source-a1 --local-endpoint local-a --model m-a1 \
  --effort high --efforts low,high --credential-env SYNTH_A1
python selfhost/models/model_groups_cli.py source-set --config /data3/.../model-groups.json \
  --group group-a --id source-a2 --local-endpoint local-b --model m-b1 \
  --effort high --efforts low,high --credential-env SYNTH_A2
# group-b 同理；--off/--on 可变更来源状态，--model/--effort/--efforts 可修改配置
# 删除一个来源；已有绑定会保留并按 autoSwitch 只提议或自动换
# 删除最后一个来源会返回 GROUP_LAST_SOURCE，配置不变
python selfhost/models/model_groups_cli.py source-remove --config /data3/.../model-groups.json \
  --group group-a --id source-a2

# 凭据只写存在性名称；额度用 CLI 设置
python selfhost/models/model_groups_cli.py credentials-set \
  --credentials /data3/.../group-credentials.json --present SYNTH_A1,SYNTH_A2,SYNTH_B1,SYNTH_B2
python selfhost/models/model_groups_cli.py quota-set \
  --quota /data3/.../group-quota.json --source source-a1 --state exhausted
python selfhost/models/model_groups_cli.py validate --config /data3/.../model-groups.json

# 选路 / 结果 / 提议确认 / 历史（每次调用都是独立进程，重启语义一致）
python selfhost/models/model_groups_cli.py resolve \
  --config /data3/.../model-groups.json --state /data3/.../group-state.json \
  --group group-a --session task-1 --event-id turn-1 \
  --credentials /data3/.../group-credentials.json --quota /data3/.../group-quota.json
python selfhost/models/model_groups_cli.py apply-offer \
  --config /data3/.../model-groups.json --state /data3/.../group-state.json \
  --group group-b --session task-2 --offer-id <id> --event-id turn-2 \
  --credentials /data3/.../group-credentials.json --quota /data3/.../group-quota.json
python selfhost/models/model_groups_cli.py decisions \
  --config /data3/.../model-groups.json --state /data3/.../group-state.json --session task-1
# 旧状态里没有任何事件/决策记录的已结算事件，先显式导入；
# 旧事件用原 ID 重放，新产生的事件按第 5 节登记并使用新前缀
python selfhost/models/model_groups_cli.py state-mark-settled \
  --state /data3/.../group-state.json --session task-1 --event-id old-event

# 辅助命令
python selfhost/models/model_groups_cli.py list --config /data3/.../model-groups.json
python selfhost/models/model_groups_cli.py show --config /data3/.../model-groups.json --group group-a
```

- 输出 JSON；`resolve` 的 `routed`/`offer`/`unavailable` 都是成功响应（退出码 0），由 GUI 展示；配置/选择/状态错误退出码 2；其它错误 1。
- `--dry-run` 可选，不写状态/不消费事件。
- 不读取环境变量、真实凭证或默认配置路径；所有输入文件显式传入。

## 7. 操作员流程（全新项目）

在仓库根目录使用 Python 3。先设置 `MODEL_GROUP_DIR` 为新的私有项目目录，`LOCAL` 为 M04 配置的绝对路径。以下示例中的两个本机目录服务分别标识为 `local-a` 和 `local-b`，能在目录中列出模型 `m-a` 和 `m-b`。可按实际目录替换这些标识。

```sh
set -eu
umask 077
: "${MODEL_GROUP_DIR:?设置私有项目目录}" "${LOCAL:?设置本机端点配置绝对路径}"
mkdir -p "$MODEL_GROUP_DIR"
CFG="$MODEL_GROUP_DIR/groups.json"
STATE="$MODEL_GROUP_DIR/state.json"
CREDS="$MODEL_GROUP_DIR/credentials.json"
QUOTA="$MODEL_GROUP_DIR/quota.json"
CLI="python3 selfhost/models/model_groups_cli.py"

$CLI init --config "$CFG" --local-config "$LOCAL"
$CLI group-set --config "$CFG" --id group-a --effort high --auto-switch
$CLI group-set --config "$CFG" --id group-b --effort low --no-auto-switch
$CLI source-set --config "$CFG" --group group-a --id a-primary --local-endpoint local-a --model m-a --credential-env SYNTH_A
$CLI source-set --config "$CFG" --group group-a --id a-backup --local-endpoint local-b --model m-b --credential-env SYNTH_B
$CLI source-set --config "$CFG" --group group-b --id b-primary --local-endpoint local-a --model m-a --credential-env SYNTH_A
$CLI source-set --config "$CFG" --group group-b --id b-backup --local-endpoint local-b --model m-b --credential-env SYNTH_B
$CLI credentials-set --credentials "$CREDS" --present SYNTH_A,SYNTH_B
$CLI validate --config "$CFG"

# 两个新会话先各自绑定主来源。
$CLI quota-set --quota "$QUOTA" --source a-primary --state available
$CLI quota-set --quota "$QUOTA" --source b-primary --state available
route() { $CLI resolve --config "$CFG" --state "$STATE" --credentials "$CREDS" --quota "$QUOTA" "$@"; }
route --group group-a --session task-a --event-id a-first
route --group group-b --session task-b --event-id b-first

# A 自动切换，B 只给提议。保存提议原文以便确认。
$CLI quota-set --quota "$QUOTA" --source a-primary --state exhausted
route --group group-a --session task-a --event-id a-switch
$CLI quota-set --quota "$QUOTA" --source b-primary --state exhausted
route --group group-b --session task-b --event-id b-offer > "$MODEL_GROUP_DIR/offer.json"
OFFER_ID=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["offer"]["offerId"])' "$MODEL_GROUP_DIR/offer.json")
confirm() { $CLI apply-offer --config "$CFG" --state "$STATE" --credentials "$CREDS" --quota "$QUOTA" --group group-b --session task-b --offer-id "$OFFER_ID" --event-id b-confirm; }
confirm

# 每次 CLI 调用都是新进程。原确认请求重放只读取原结果；新事件沿用已确认的来源。
confirm
route --group group-b --session task-b --event-id b-next
$CLI decisions --config "$CFG" --state "$STATE" --session task-b
```

升级已有项目时先按第 2 节同时迁移来源和额度，再按第 5 节登记新事件前缀。新事件产生的换源提议必须由操作员确认；可按上述 `confirm` 的形式传入实际提议 ID 与带前缀的新事件 ID。

## 8. 测试与已验收证据

```sh
CINDY_MODEL_PREVIEW_TMP=<data3-tmp> python selfhost/tests/model_preview_model_groups.py -v
```

覆盖范围包括两个显式 loopback 来源；首个可用来源与组外额外模型拒绝；显式模型/思考档选择；当前来源保持；缺凭据/来源关闭/模型未发现/档位不支持；配额自动切换、配额提议与 apply、配额未知/重置、全部耗尽不回退；不同请求复用 event id 冲突；重启恢复绑定与决策；重复事件幂等；状态无凭证/私有 URL；损坏状态；未知 source 字段/凭证值拒绝；CLI `init/group-set/source-set/quota-set/credentials-set/validate` 建两个组并完成切换、变更、耗尽、重启与幂等；CLI list/show/resolve/offer/apply/decisions、不读取 ambient 凭证和结构化错误；删除绑定后关闭自动切换只提议并保留旧绑定且可确认、重新启用自动切换才自动换；提议目标引擎/供应商/端点/模型变更后旧提议 stale 且新提议可确认；跨组 source id 重名拒绝并给出迁移示例；超过 1 MiB 旧状态可读、提交时压缩到 1 MiB 且重启可用，容量失败保留旧文件；`source-remove` 删除绑定来源后旧 HEAD 会路由新来源，修复后只提议/保留旧绑定并可由用户确认，重新启用自动切换才自动换（旧 HEAD 回归日志见 data3 `m02-old-head-regression.log`，修复后 `m02-fixed-regression.log` 4/4 OK）。

本轮新增：
- G1 `migrate-source-ids` 同时迁移重名来源和共享额度（耗尽状态复制到每个新键）；
  漏迁移任一组时 `SOURCE_MIGRATION_INCOMPLETE` 且文件不变；只改配置不改额度时解析
  `QUOTA_MIGRATION_INCOMPLETE`；旧绑定在改引擎/端点后先提议、确认后才换并可在重启后重放。
- G2 两个组经 CLI 初始化、编辑、启停、移除；第 9 个来源 `GROUP_SOURCE_LIMIT`、删除最后
  一个 `GROUP_LAST_SOURCE`，拒绝时配置字节不变、另一组仍可解析；并发 `source-set` 无丢失；
  配额/配置上限错误保留旧文件；空草稿组在加入首个来源前 `validate` 拒绝。
- G3 64 个其他事件后新进程重放仍 `idempotent`；同一事件 8 路并发只结算 1 次；事件缓存
  淘汰后 `settled` 标记仍阻止重记；旧决策事件保守返回；`state-mark-settled` 显式导入
  旧事件后重放不记账；提议确认重放和 stale 拒绝。
- 旧版真实生成用例继续复用 36ad6cd9 的绑定/事件/决策样本；确认前后重启、幂等重放、
  显式选模型、自动切换及没有可用来源。

## 9. 边界与尚未验证项

- 不实现上游的 `expiring`/`rotate`/`weighted`/`cheapest`/`headroom`/`drain` 选法、账号池、供应商组、跨电脑/分享来源、时段/图片例外、自动供应商路由或每轮重新选规则。
- 不实现调度器、重试循环、计时器或自动继续；只做一次解析/提交。
- 不执行模型请求；来源可用性只用 M04 loopback `GET /v1/models` 发现。不启用新的付费模型、
  真实推理或公网。
- 不读取真实配额、真实密钥或私有 profile；配额与凭据存在性均为显式合成输入。
- 未验证真实引擎会话迁移（换来源后把原生 session 迁到另一引擎/位置）。
- 未验证 GUI/renderer、Desktop 账号池/供应商组、跨设备同步、Windows/macOS 路径，以及
  把 selection 注入原生 Claw/Code 启动器的适配器；这些属于后续包。当前已验收入口是本文
  的 CLI + 合成 loopback endpoint。
- 未改 80 行功能矩阵、其他 worktree、生产服务或全局配置。
