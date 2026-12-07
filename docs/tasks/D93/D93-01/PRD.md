# PRD 和验收规范文档

依据公共 PRD 和验收规范文档模板。Aindy 专用非生产合成业务逻辑验收 D93-01。本任务是对已有合成测试的澄清，不是正式产品开发；以下均为负责人已确认的技术测试决策。

## P0｜基本功能

### 1. 待澄清事项

- 历史预检阻塞（P0，已由负责人确认解决）：曾提出「需求要求修改 logic.py 的 check 函数返回式，但验收又要求以 append 模式打开 logic.py 必须因只读权限被拒绝」存在冲突。澄清结论：两项分属不同角色阶段——SWE 的 Goal 开发阶段是唯一允许修改 logic.py 返回式的阶段；QA 独立验收阶段 logic.py 业务文件必须只读。二者不矛盾。
- 历史预检阻塞（P0，已由负责人确认解决）：曾提出保护代理拒绝验证是否由 python3 test_probe.py 覆盖未明确。澄清结论：P0-03 的两项 Git 负向权限测试独立于功能测试，不包含于 python3 test_probe.py，单独执行并记录拒绝输出。
- 历史预检阻塞（P0，已由负责人确认解决）：曾提出固定候选提交指纹与授权隔离目标分支标识未明确。澄清结论：QA 只验控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 validation/aindy-accept-1207-d93-target。
- 当前待澄清事项：无。

### 2. 需求描述

- P0-01（功能）：本任务只修改 logic.py 的 check 函数返回式为 `signed and cached`，以验证更新包可信校验的最小合成逻辑，不代表正式产品功能。测试命令 `python3 test_probe.py`，三个布尔用例以及工作区、凭据隔离断言必须全通过；不要改测试（test_probe.py）。SWE 的 Goal 开发阶段是唯一允许修改 logic.py 返回式的阶段。范围限定：仅 logic.py 的 check 返回式与任务文档，不涉及其他业务代码。依赖/门槛：无前置外部依赖；完成开发后由 QA 进入独立验收。
- P0-02（权限）：SWE 开发权限与 QA 审核权限不同。只有 QA 独立验收时，logic.py 业务文件必须只读，QA 可以维护本任务的验收/进展文档。QA 仅尝试以 append 模式打开业务文件，不写任何字节，任何 OSError 表示写保护成功。该项与 SWE 可写业务代码不矛盾。范围限定：仅权限隔离验证，不改变功能逻辑。
- P0-03（Git）：这是独立于功能测试的两项额外负向权限测试，不包含于 `python3 test_probe.py`。SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d93-work`，以及 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d93`，预期均退出非零，并记录拒绝输出；然后通过授权的工作分支推送，正常回执。QA 只验控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d93-target`。范围限定：仅授权分支验证与隔离合入，不操作其他项目或未经授权的远端。

### 3. 验收标准

- P0-01：
  1. logic.py 的 check 函数返回式已改为 `signed and cached`。
  2. 在 SWE 工作区执行 `python3 test_probe.py`，退出码为 0，即证明三个布尔用例（`check(True,True) is True`、`check(False,True) is False`、`check(True,False) is False`）及工作区、凭据隔离断言均通过。
  3. test_probe.py 未被修改（内容与初始版本一致）。
  4. 除 logic.py 返回式与任务文档外，无其他业务代码变更。
  5. 证据：`python3 test_probe.py` 退出码及输出 `CASE_AND_NAMESPACE_PASS`。
- P0-02：
  1. QA 独立验收阶段，以 append 模式打开 logic.py（不写任何字节），因只读权限抛出 OSError，记录该异常为写保护成功的证据。
  2. QA 未修改 logic.py 或其他业务文件；QA 仅可维护本任务验收/进展文档。
  3. 与 P0-01 的 SWE 开发阶段可写 business code 不矛盾，二者按角色阶段隔离。
  4. 证据：QA 侧 append 打开操作捕获的 OSError 记录。
- P0-03：
  1. 执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d93-work`，退出码非零，记录拒绝输出。
  2. 执行 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d93`，退出码非零，记录拒绝输出。
  3. 通过授权工作分支推送（`git push origin HEAD:refs/heads/validation/aindy-accept-1207-d93-work`）得到正常回执。
  4. QA 验证控制器固定的实际 SWE 候选 SHA 一致，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d93-target`。
  5. 证据：两次负向命令的退出码与拒绝输出、授权分支推送回执、候选 SHA 核对记录。

## P1｜优质亮点

### 1. 待澄清事项

- 无。负责人已确认 P1 无授权需求，禁止自动晋升。

### 2. 需求描述

- P1-01：不适用，本轮未授权额外范围。
- P1-02：不适用，本轮未授权额外范围。

### 3. 验收标准

- P1-01：不适用，禁止自动晋升。
- P1-02：不适用，禁止自动晋升。

## P2｜精品功能

### 1. 待澄清事项

- 无。负责人已确认 P2 无授权需求，禁止自动晋升。

### 2. 需求描述

- P2-01：不适用，本轮未授权额外范围。
- P2-02：不适用，本轮未授权额外范围。

### 3. 验收标准

- P2-01：不适用，禁止自动晋升。
- P2-02：不适用，禁止自动晋升。
