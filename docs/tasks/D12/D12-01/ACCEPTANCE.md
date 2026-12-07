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
