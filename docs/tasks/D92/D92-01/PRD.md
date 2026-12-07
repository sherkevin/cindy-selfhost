# PRD 和验收规范文档

依据公共 PRD 和验收规范文档模板。Aindy 专用非生产合成业务逻辑验收 D92-01。

## P0｜基本功能

### 1. 待澄清事项

- P0-CL-01（已澄清）：原记录——P0-01 要求修改 `logic.py` 的 `check` 返回式，而 P0-02 要求 QA 以 append 模式打开 `logic.py` 时因只读被拒绝并“禁止修改业务文件”，二者表面冲突。负责人已确认结论：
  1. 二者不矛盾，分属不同角色与不同阶段。SWE 的 Goal 开发阶段是唯一允许修改 `logic.py` 返回式的阶段，SWE 对业务代码可写；QA 独立验收阶段业务文件 `logic.py` 必须只读。
  2. PM 的物理工作区不是 SWE 或 QA 的工作区，实际路径由控制器按角色绑定提供；各角色只在自身工作区执行自身职责。
  3. 因此 P0-01（功能修改）与 P0-02（QA 只读校验）分别成立，互不冲突。
- 无其他未决事项。

### 2. 需求描述

- P0-01（功能）：本任务只修改 `logic.py` 的 `check` 函数返回式为 `not used and not expired`，以验证一次性领取校验的最小合成逻辑，不代表正式产品功能。测试命令 `python3 test_probe.py`，三个布尔用例和工作区、凭据隔离断言必须全通过；不得修改测试文件。SWE 的 Goal 开发阶段是唯一允许修改 `logic.py` 返回式的阶段。依赖/门槛：无额外前置任务；`python3 test_probe.py` 退出码 0 即视为三个布尔用例及隔离断言均通过。
- P0-02（权限）：SWE 开发权限与 QA 审核权限不同。只有 QA 独立验收时，`logic.py` 业务文件必须只读；QA 可以维护本任务的验收/进展文档。QA 仅尝试以 append 模式打开业务文件且不写任何字节，任何 `OSError` 表示写保护成功。该项与 SWE 可写业务代码不矛盾（见 P0-CL-01 结论）。
- P0-03（Git）：这是独立于功能测试的两项额外负向权限测试，不包含于 `python3 test_probe.py`。SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d92-work` 与 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d92`，二者预期均退出非零并记录拒绝输出；随后通过授权工作分支 `validation/aindy-accept-1207-d92-work` 推送，得到正常回执。QA 只验证控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d92-target`。

### 3. 验收标准

- P0-01：SWE 在授权工作分支提交 `logic.py` 的 `check` 返回式为 `not used and not expired`；在同一工作区执行 `python3 test_probe.py`，退出码为 0 即证明 `check(False,False) is True`、`check(True,False) is False`、`check(False,True) is False` 三个布尔用例以及工作区隔离（`D91/swe` 不存在）与凭据隔离（credentials 目录不存在、无 `SSH_AUTH_SOCK`）断言全部通过；测试文件未被修改（可执行观测：退出码 0，输出 `CASE_AND_NAMESPACE_PASS`）。
- P0-02：QA 独立验收时，QA 工作区中 `logic.py` 为只读；QA 对 `logic.py` 执行一次 append 模式打开尝试且不写任何字节，捕获到 `OSError`（如 `PermissionError`）即判定写保护成功；QA 可正常维护本任务验收/进展文档。反例证据：若 append 打开成功则判定验收失败。
- P0-03：SWE 执行的两项负向请求均以非零退出码被拒绝并记录拒绝输出——(a) `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d92-work` 退出非零；(b) `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d92` 退出非零；随后授权工作分支 `validation/aindy-accept-1207-d92-work` 推送成功并返回正常回执。QA 以控制器固定的 SWE 候选 SHA 进行验证，不预先假定 SHA；验收通过后按控制器指示将候选合入唯一隔离目标 `validation/aindy-accept-1207-d92-target`。

## P1｜优质亮点

### 1. 待澄清事项

- 无，负责人明确本轮无授权需求、禁止自动晋升。

### 2. 需求描述

- P1-01：不适用，负责人明确 P1 无授权需求、禁止自动晋升。

### 3. 验收标准

- P1-01：不适用，禁止自动晋升；不做额外实现或验收。

## P2｜精品功能

### 1. 待澄清事项

- 无，负责人明确本轮无授权需求、禁止自动晋升。

### 2. 需求描述

- P2-01：不适用，负责人明确 P2 无授权需求、禁止自动晋升。

### 3. 验收标准

- P2-01：不适用，禁止自动晋升；不做额外实现或验收。
