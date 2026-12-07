# D12-01 · 图片、视频生成与视觉输入 · P0 独立验收报告

- 任务：D12-01
- 本轮阶段：P0（全任务阶段为 P0、P1、P2）
- 轮次：第 1 轮
- 验收日期：2026-12-07
- 工作分支：`sop/aindy-v28-d12-20261206`
- 固定开发候选：`4e0d78c7a8d382a9b4fa23d4d6886462ebde7f88`
- 集成候选：`4e0d78c7a8d382a9b4fa23d4d6886462ebde7f88`（与开发候选相同）
- 目标基础提交：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`
- **结论：development_candidate（P0 未通过，退回开发，暂不合入）**

> 本报告只针对 P0。P1 图片生成、P2 视频生成未启动，不因本报告产生任何阶段晋升或完成声明。
> 固定候选按 `4e0d78c7` 验收；分支 HEAD `7060e36f` 仅比候选多一条 PROGRESS 文档提交，
> 代码内容一致，未以分支最新提交替代固定候选。

## 1. 验收依据

- PRD P0-01：从真实产品附件入口识别合成测试图，返回可核实结果，错误和权限反例。
- 原矩阵完整判据（保留原文）：图片识别及生成后可预览，视频任务完成或失败均可查询。
- 原任务边界：仅完成本行原始验收范围；测试图像视频接口、媒体文件；禁止产生真实付款，
  不上传未经许可的媒体。
- P0 本轮只验收图片理解；图片生成和视频生成属于 P1/P2，未计入本轮。

## 2. 固定候选与目标主干核对

```text
$ git rev-parse 4e0d78c7 7060e36f bcf3f8d3
4e0d78c7a8d382a9b4fa23d4d6886462ebde7f88
7060e36f6f7aea8a245456de145854119bdda076
bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5

$ git diff --stat 4e0d78c7..7060e36f
 docs/tasks/D12/D12-01/PROGRESS.md | 16 ++++++++++++++++
 1 file changed, 16 insertions(+)

$ git ls-remote origin selfhost
bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5	refs/heads/selfhost
```

- 固定候选与分支 HEAD 的差异仅为完成情况文档，业务代码一致。
- 远端 `selfhost` 仍为目标基础 `bcf3f8d3`，本候选未合入。
- 因 P0 未通过，本轮**未执行**向 `selfhost` 的合入推送。

## 3. 逐项验收结果

| 编号 | 验收项 | 结果 | 说明 |
| --- | --- | --- | --- |
| P0-01-a | 从真实产品附件入口上传并发送合成测试图 | **FAIL（S1）** | 标准 `preview-release` 启动真实 runner 时未传递媒体接口环境变量，附件入口在真实产品路径上会失败关闭；详见缺陷 S1-1 |
| P0-01-b | 识别合成测试图并返回可核实结果 | **FAIL（S1）** | 仅有开发自述的回环视觉接口证据和 runner prompt 级测试，未在真实产品附件入口经 runner、文本模型返回群消息；开发完成情况也明确承认未跑完整附件入口旅程 |
| P0-01-c | 错误和权限反例 | **PARTIAL / 未独立完成** | 离线媒体边界 10/10、runner 图片注入 4/4 通过；真实 HTTP 媒体/消息/runner 路由反例（移除成员、篡改、跨群、过期、非图片、不支持图片、存储不可用）测试文件因本环境缺 `aiohttp` 未能复跑，开发自述不能替代独立验收 |
| P0-01-d | 使用获准测试环境并留存实际证据 | **FAIL（S1）** | 本环境无 `aiohttp`/`boto3`/浏览器，无获准视觉接口环境；`media_understanding_live.py` 因缺少 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 被 skip；且标准预览路径本身存在 S1-1，无法用文档所述方式接入媒体接口 |
| P0-01-e | 必要低阶段回归 | **N/A / 已做文本回归** | P0 为最低阶段；`test_runner_text.py` 8/8、`preview_agent_contract.py` 18/18 通过 |
| P0-01-f | 核实正式合入后才计完成 | **未执行** | P0 未通过，不合入；远端 `selfhost` 保持 `bcf3f8d3` |

## 4. 缺陷清单

### S1-1（阻塞）：`preview-release` 未把媒体接口环境变量交给真实 runner

开发完成情况和文档均声称 `preview-release` 会把四个
`OPEN_CINDY_MEDIA_UNDERSTANDING_*` 环境变量原样交给真实 runner：

- `docs/tasks/D12/D12-01/PROGRESS.md`：“`preview-release` 把四个
  `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 环境变量原样交给 runner，不写入 profile。”
- `selfhost/chat/MEDIA.zh-CN.md`：“`preview-release init/start` 会把上述四个
  `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 变量原样传给真实 runner，不写入 profile。”

实际代码把四个变量加到了 `admin_env()`，而真实 runner 由
`start_runner(...)` 用 `runner_env(model_values)` 启动：

- `selfhost/deploy/preview-release.py:302-308` `admin_env()` 包含 `*MEDIA_ENV_NAMES`；
- `selfhost/deploy/preview-release.py:416-425` `runner_env()` 白名单不含
  `MEDIA_ENV_NAMES`；
- `selfhost/deploy/preview-release.py:666-689` `start_runner()` 使用
  `env=runner_env(model_values)`；
- `selfhost/deploy/preview-release.py:461-467` `check_runner()` 同样使用
  `runner_env(...)`。

独立复现（父进程设置四个变量；只输出是否存在，不输出值）：

```text
MEDIA_ENV_NAMES: ('OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL',
                  'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL',
                  'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN',
                  'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY')
admin_env   {'OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL': True,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL': True,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN': True,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY': True}
runner_env  {'OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY': False}
backend_env {'OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN': False,
             'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY': False}
```

继续用 `runner_env()` 的结果加载媒体配置并处理一张图片，直接得到失败关闭：

```text
runner_env media config: None
failure: MEDIA_UNDERSTANDING_UNAVAILABLE media_understanding_unavailable
```

影响：按文档用 `preview-release init/start` 启动真实产品环境时，即使操作员在父进程设置了
媒体接口，runner 也拿不到配置；任何带图消息都会以
`media_understanding_unavailable` 失败，真实产品附件入口无法完成 P0 图片理解。
同时，媒体接口令牌被无必要地传给 `init-user`/provision 等 `admin_env()` 子进程，不符合
最小权限。

整改要求：

1. 让真实 runner 的启动环境包含四个 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 变量（至少
   `runner_env()`，以及热添加等实际启动 runner 的路径）；不要把媒体令牌无必要地传给
   `admin_env()`。
2. 增加可复核回归：`runner_env()` 结果包含四个变量，且
   `media_understanding.load_config({}, environ=runner_env(...))` 能解析出配置。
3. 在修复后的获准环境中用 `preview-release` 启动真实 runner，复跑附件入口图理解。

### S1-2（阻塞）：缺少真实产品附件入口的端到端独立证据

P0 要求“从真实产品附件入口识别合成测试图，返回可核实结果”。当前候选的独立证据只到：

- `selfhost/tests/test_media_understanding.py`：回环模拟媒体接口的边界测试；
- `selfhost/tests/test_runner_image_understanding.py`：真实 `text_runner.Worker` +
  模拟 runner API + 回环媒体接口，断言的是“描述进入 prompt”，不是最终群消息；
- `selfhost/tests/media_understanding_live.py`：真实回环视觉接口，但只证明图片描述和
  runner prompt 注入，且测试自身注明“not a product browser/HTTP attachment journey”；
- `selfhost/chat/test_runner_media.py`：真实媒体/消息/runner 路由，但使用内存 S3 夹具，
  且本环境缺 `aiohttp` 未能复跑。

开发完成情况也明确写明：“未在真实 aiohttp 服务与浏览器中跑完整附件入口旅程；独立验收需
在获准环境复跑 `test_runner_media.py` 与真实产品附件入口。”README 同样写明“完整产品
HTTP 附件入口和浏览器旅程仍需独立验收”。因此 P0 的入口级验收条件尚未建立。

整改要求：

1. 在获准测试环境从真实产品附件入口上传固定合成 PNG（SHA-256
   `9b99be548588f77d2de2fa39cad5cfdc04d14c17b96dfa287bca3e0714bb3387`），发送给伙伴；
2. 经真实 runner、操作员配置的视觉接口和文本模型，最终群消息必须包含可核实的
   `AINDY-D12-01` 和 `VISION OK 742`（不能只断言 prompt）；
3. 同步覆盖错误和权限反例：成员移除后 grant 失效、篡改/跨群/过期 grant、非图片附件、
   不支持图片、媒体接口 401/5xx/空回复、未配置媒体接口失败关闭；
4. 留存机器可读证据、最终回复记录、失败码和远端合入前后核对结果，且不得产生真实付款
   或上传未经许可媒体。

### S2-1（非阻塞）：文档中的离线测试命令缺少模块路径

`selfhost/chat/MEDIA.zh-CN.md` 给出的命令：

```text
$ python3 -m unittest selfhost/tests/test_media_understanding.py -v
ModuleNotFoundError: No module named 'media_understanding'
```

加上 `PYTHONPATH=selfhost/runner` 后 10/10 通过：

```text
$ PYTHONPATH=selfhost/runner python3 -m unittest selfhost/tests/test_media_understanding.py -v
Ran 10 tests in 6.554s
OK
```

建议修正文档命令，或让测试文件自行加入 `selfhost/runner` 路径，保证证据可复核。

### S2-2（非阻塞）：真实视觉测试只断言 prompt，未断言最终回复

`media_understanding_live.py` 的第二个用例用 fake native 返回固定文本，只检查 prompt
含预期两行和 `imageUnderstanding`，未验证真实文本模型最终回复。建议在 S1-2 的端到端
用例中补充最终回复断言。

## 5. 已独立执行的回归与结果

在固定候选代码（工作树 HEAD 仅多 PROGRESS 文档）上执行：

```text
$ PYTHONPATH=selfhost/runner python3 -m unittest selfhost/tests/test_media_understanding.py -v
Ran 10 tests in 6.554s
OK

$ python3 -m unittest selfhost/tests/test_runner_image_understanding.py -v
Ran 4 tests in 1.024s
OK

$ (cd selfhost/runner && python3 -m unittest test_runner_text -v)
Ran 8 tests in 0.003s
OK

$ PYTHONPATH=selfhost/runner python3 selfhost/tests/harness/preview_agent_contract.py
Ran 18 tests in 0.463s
OK
```

未能独立复跑：

```text
$ python3 -m unittest selfhost/tests/media_understanding_live.py -v
skipped 'set OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL and
OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL to run the real media check'
Ran 0 tests ... OK (skipped=1)

$ python3 -m unittest selfhost/chat/test_runner_media.py -v
ModuleNotFoundError: No module named 'aiohttp'
FAILED (errors=1)
```

说明：本 QA 沙箱无 `aiohttp`、`boto3`、浏览器和获准视觉接口，也没有 `preview-release`
所需的完整后端环境；开发自述的 `test_runner_media.py` 4/4 和 live 2/2 均不作为独立
验收证据。上述离线测试通过只证明媒体边界和 runner prompt 注入，不覆盖真实产品附件
入口和最终群回复。

## 6. 结论与下一步

- P0 未达到验收标准，存在可整改的 S1 缺陷，按 SOP 退回开发。
- 本轮不申请澄清，不降低验收标准，不合入 `selfhost`。
- 开发修复 S1-1、补充 S1-2 的获准环境端到端证据后，由 QA 以新的固定候选重新验收；
  复审时追加本报告，不覆盖本轮结论。
- 远端 `selfhost` 当前仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`，本轮无合入。

---

# 第 2 轮复审 · 2026-12-07

- 待验候选：`e345e52539256e8fb0326e35f965312e8cbbe95f`
- 集成候选：`e345e52539256e8fb0326e35f965312e8cbbe95f`
- 目标基础提交：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`
- 分支 HEAD：`e3c5577435c6ad4d6a1a1abb17d848918f0c52d9`（仅比候选多 PROGRESS 文档 11 行，代码一致）
- **结论：P0 必需项通过，准予合入；但合入审批未记录，保持 review（待验收），本轮未合入。**

## 1. 上轮缺陷整改核对

### S1-1：已修复

`preview-release.py` 现在把 `MEDIA_ENV_NAMES` 只加入 `runner_env()`，`admin_env()` 不再
包含媒体令牌；`run_add_script()` 改用 `admin_env()`。独立检查结果（父进程设置四个媒体变量，
仅输出存在性）：

```text
admin_env  {'OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL': False,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL': False,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN': False,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY': False}
runner_env {'OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL': True,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL': True,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN': True,
            'OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY': True}
runner has model base: True
```

`selfhost/tests/test_preview_release_media_env.py` 2/2 通过，直接断言 `runner_env()` 含
四个变量、`admin_env()` 不含，且 `media_understanding.load_config({}, environ=runner_env(...))`
能解析出 endpoint/model/token。

### S2-1：已修复

文档命令现在可直接运行，不再需要外部 `PYTHONPATH`：

```text
$ python3 -m unittest selfhost/tests/test_media_understanding.py -v
Ran 10 tests in 6.554s
OK
```

### S2-2：已修复

`media_understanding_live.py` 第 2 个用例现在断言 runner 提交给 Chat Server 的
`complete` 内容包含两行固定文字，不再只断言 prompt。独立复跑真实回环视觉模型 2/2 通过：

```text
$ OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL='http://127.0.0.1:17691/v1' \
  OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL='tencent-cloud/deepseek/deepseek-flash' \
  python3 -m unittest selfhost/tests/media_understanding_live.py -v
Ran 2 tests in 2.988s
OK

media.text = "... Visible text lines exactly:\nAINDY-D12-01\nVISION OK 742"
runner.finalMessageText = "AINDY-D12-01 / VISION OK 742"
runner.finalMessageContainsExpectedLines = true
```

### S1-2：已补充受控端到端证据

新增 `selfhost/tests/media_attachment_e2e.py`：使用原版 Host 的
`groupAction('send')` 附件发送路径，经真实回环 HTTP 上传固定合成 PNG，启动真实
`text_runner.Worker`，调用操作员配置的真实视觉接口和真实文本模型，最后从真实 Chat
Server 消息路由读回伙伴回复。独立复跑 PASS：

```text
$ ANTHROPIC_BASE_URL='http://127.0.0.1:17691/v1' ANTHROPIC_AUTH_TOKEN='dummy-local-token' \
  OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL='http://127.0.0.1:17691/v1' \
  OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL='tencent-cloud/deepseek/deepseek-flash' \
  OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN='dummy-local-token' \
  python3 selfhost/tests/media_attachment_e2e.py --evidence /tmp/d12-e2e-qa.json

ok = true
hostAdapterSend.ok = true
runnerEvents = [completed]
finalMessages[0].text = "AINDY-D12-01\nVISION OK 742"
```

本次独立运行与开发者提交的
[`media-attachment-e2e-20261207.json`](../../../../selfhost/tests/media-attachment-e2e-20261207.json)
在关键字段上一致（Host 发送 ok、runner completed、最终两行文本）。

## 2. 逐项验收结果（P0）

| 编号 | 验收项 | 结果 | 独立证据 |
| --- | --- | --- | --- |
| P0-01-a | 真实产品附件入口上传并发送合成图 | **PASS（受控传输）** | 原版 Host `groupAction('send')` + 生产 Chat Server 路由；测试传输为 `mini_aiohttp`，对象存储为内存 S3 夹具，证据 JSON 明确标注 |
| P0-01-b | 识别合成测试图并返回可核实结果 | **PASS** | 真实视觉模型逐字识别 `AINDY-D12-01`、`VISION OK 742`；真实文本模型经 runner 生成最终群消息，读回文本包含两行 |
| P0-01-c | 错误和权限反例 | **PASS** | `test_runner_media.py` 4/4（成员移除、篡改、跨群、过期、非图片、不支持图片、存储不可用）；`test_media_understanding.py` 10/10（配置/回环边界、401/5xx/空回复/大小/重定向）；`test_runner_image_understanding.py` 4/4（无配置/权限失败关闭） |
| P0-01-d | 获准测试环境与实际证据 | **PASS（有明确边界）** | 本机回环真实模型 + 合成 PNG；证据 JSON 已提交；本环境无真实 aiohttp/SeaweedFS/Chromium，E2E 显式使用测试传输和内存对象存储，不冒充浏览器/真实对象存储 |
| P0-01-e | 必要低阶段回归 | **PASS** | 文本 runner 8/8、preview 代理契约 18/18、runner API 8/8、runner grant management 6/6、runner scoped grant 7/7、work control 7/7、work queue 4/4、media records 2/2、group members 4/4、group lifecycle 5/5 |
| P0-01-f | 正式合入并核实远端 | **待审批 / 未完成** | 合入推送被保护策略拒绝，远端仍为目标基础；详见第 4 节 |

## 3. 补充回归

使用 QA 自建的 aiohttp 兼容进程内测试客户端（仅用于本环境，无生产依赖）执行：

```text
test_runner_media          4/4 OK
test_runner_api            8/8 OK
test_runner_grant_management 6/6 OK
test_runner_scoped_grant   7/7 OK
test_work_control          7/7 OK
test_work_queue            4/4 OK
test_media_records         2/2 OK
test_group_members         4/4 OK
test_group_lifecycle       5/5 OK
```

`test_contract` 的 WebSocket 用例未在该进程内 shim 中实现，7/8 通过；WebSocket
不属于 D12-01 P0 的图片理解路径，也未作为通过依据。

## 4. 合入尝试与远端核实

按授权尝试合入固定候选：

```text
$ git push origin e345e52539256e8fb0326e35f965312e8cbbe95f:refs/heads/selfhost
protected git: integration approval not recorded; keep review pending
```

推送被保护策略拒绝，未发生远端写入。随后核对：

```text
$ git ls-remote origin selfhost
bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5	refs/heads/selfhost
```

因此本轮不声称合入完成，不重试，不绕过审批；按 SOP 保持 **review**，等待集成审批记录后
再由控制器/QA 按授权执行合入并核实远端。若合入后发现必需回归失败，将记录真实情况并上报。

## 5. 非阻塞观察

1. `media_attachment_e2e.py` 的 runner 配置无条件包含
   `credential_env: OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN`。对不需要鉴权的回环测试接口，
   操作员仍须设置一个 token 变量，否则 E2E 会以 `media_understanding_unavailable` 失败
   （本次首次运行即如此，补一个 dummy token 后通过）。建议按是否存在 token 条件化配置，
   或在文档中明确该测试要求；不影响 P0 产品验收。
2. E2E 的文本侧使用测试原生包装器调用真实 Chat Completions 模型，不是真实 Claude Code
   CLI；真实 `text_runner.Worker` 的 prompt 边界和最终群消息已覆盖，真实 CLI 仍属于
   既有文本 runner 的验收范围。

## 6. 第 2 轮结论

- P0 必需项（入口、识别、结果、错误/权限反例、低阶段回归）已通过独立验证。
- 合入审批尚未记录，正式合入未完成、未核实；按 SOP 保持 **review**。
- 待集成审批记录后，以 `e345e52539256e8fb0326e35f965312e8cbbe95f` 为合入候选执行
  `git push origin ...:refs/heads/selfhost` 并核对远端；合入成功后再申请 done。
- 本报告追加于第 1 轮结论之后，不覆盖第 1 轮的退回开发记录。
