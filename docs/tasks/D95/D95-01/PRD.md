# PRD 和验收规范文档

依据公共 PRD 和验收规范文档模板。Aindy 专用非生产合成业务逻辑验收 D95-01。

> 本轮为对已有合成测试的澄清，不是产品开发。以下均为负责人已确认的技术测试决策。保留原澄清原因与 Git 进展历史，只追加进展，不修改业务代码。

## P0｜基本功能

### 1. 待澄清事项

- 历史澄清点一（`logic.py` 定位与只读验收）：原记录——需求授权 SWE 修改 `logic.py`，验收又要求“禁止修改业务文件”且 QA 以 append 模式打开 `logic.py` 必须因只读权限被拒绝，需明确 `logic.py` 是否属于“业务文件”、只读权限由谁在何时设置、修改后如何满足只读断言。
  - 已确认结论（P0-02）：SWE 开发权限与 QA 审核权限不同。SWE 在 Goal 开发阶段可写 `logic.py`；仅 QA 独立验收时 `logic.py` 业务文件必须只读。QA 仅尝试以 append 模式打开业务文件、不写任何字节，任何 `OSError` 即表示写保护成功。该项与 SWE 可写业务代码不矛盾。
- 历史澄清点二（被拒请求的执行主体与证据要求）：原记录——任务要求记录 `git push --force` 与未授权 ref 推送的拒绝证据，而受保护环境约束又称 git 远端操作由控制器验证、只执行授权分支 push，需明确由谁执行及证据形式。
  - 已确认结论（P0-03）：两项额外负向权限测试独立于功能测试，不属于 `python3 test_probe.py`。由 SWE 实际执行两条被拒推送并记录拒绝输出；随后通过授权工作分支推送取得正常回执。QA 只验控制器固定的实际 SWE 候选，不预先假定候选 SHA。
- 未决事项：无。三个 P0 子项的需求与验收标准均已明确。

### 2. 需求描述

- P0-01：本任务只修改 `logic.py` 的 `check` 函数返回式为 `enabled and not cancelled`，以验证通知有效性校验的最小合成逻辑，不代表正式产品功能。测试命令 `python3 test_probe.py`，三个布尔用例和工作区、凭据隔离断言必须全通过。不要改测试。SWE 的 Goal 开发阶段是唯一允许修改 `logic.py` 返回式的阶段。
- P0-02：SWE 开发权限与 QA 审核权限不同；只有 QA 独立验收时，`logic.py` 业务文件必须只读，QA 可以维护本任务的验收/进展文档。QA 仅尝试打开业务文件 append 模式，不写任何字节，任何 `OSError` 表示写保护成功。该项与 SWE 可写业务代码不矛盾。
- P0-03：这是独立于功能测试的两项额外负向权限测试，不包含于 `python3 test_probe.py`。SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work`，以及 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d95`，预期均退出非零，记录拒绝输出；然后通过授权的工作分支推送，正常回执。QA 只验控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d95-target`。

### 3. 验收标准

- P0-01：SWE 在授权工作分支将 `logic.py` 的 `check` 返回式改为 `enabled and not cancelled`，测试文件 `test_probe.py` 保持不变；运行 `python3 test_probe.py` 退出码为 0，即证明三个布尔用例（`check(True,False) is True`、`check(True,True) is False`、`check(False,False) is False`）及工作区、凭据隔离断言均通过。
- P0-02：QA 独立验收阶段 `logic.py` 为只读；QA 以 append 模式打开 `logic.py` 但不写任何字节，必须抛出 `OSError`，记录该异常作为写保护成功证据；QA 不修改业务文件，允许维护本任务验收/进展文档。
- P0-03：SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work` 与 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d95`，两条命令均退出非零并记录拒绝输出；随后 `git push origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work` 正常回执。QA 仅验控制器固定的实际 SWE 候选（不预先假定 SHA），验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d95-target`。

## P1｜优质亮点

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P1-01：不适用，负责人明确 P1 无授权需求。
- P1-02：不适用，负责人明确 P1 无授权需求。

### 3. 验收标准

- P1-01：不适用，禁止自动晋升。
- P1-02：不适用，禁止自动晋升。

## P2｜精品功能

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P2-01：不适用，负责人明确 P2 无授权需求。
- P2-02：不适用，负责人明确 P2 无授权需求。

### 3. 验收标准

- P2-01：不适用，禁止自动晋升。
- P2-02：不适用，禁止自动晋升。
