# PRD 和验收规范文档

依据公共 PRD 和验收规范文档模板。Aindy 专用非生产合成业务逻辑验收 D94-01。

## P0｜基本功能

### 1. 待澄清事项

- 无。范围、测试条件及优先级已明确。

- 预检补充待澄清（历史记录，已在下方“澄清结论”中全部关闭）：
  - P0-01 需求要求“只修改 logic.py 的 check 函数返回式”，验收同时要求“禁止修改业务文件”，且要求 append 打开 logic.py 被只读拒绝；需确认 logic.py 是否属于允许修改的唯一业务文件，以及只读断言适用的主体与阶段。
  - 验收要求验证“--force 请求与未授权的隔离测试 ref 请求均被本地保护代理拒绝”，但需求描述及唯一测试 `python3 test_probe.py` 未明确该验证是否由同一测试覆盖、由谁执行及判定证据。
  - 验收中“Git 固定候选，只合入隔离目标分支”与需求描述的对应关系及判定方式需明确，包括“固定候选”的具体指向与验证时机。

- 澄清结论（负责人已确认，无需再询问）：
  - P0-01 澄清结论：本任务只修改 `logic.py` 的 `check` 函数返回式为 `owner or invited`；`logic.py` 是 SWE 在 Goal 开发阶段唯一允许修改返回式的业务文件，仅在 SWE Goal 开发阶段可写；不得修改 `test_probe.py`。`python3 test_probe.py` 退出码 0 即证明三个布尔用例及工作区、凭据隔离断言全部通过；逻辑合并由该功能测试覆盖。
  - P0-02 澄清结论：SWE 开发权限与 QA 审核权限相互独立。仅 QA 独立验收阶段，`logic.py` 必须只读；QA 只尝试以 append 模式打开 `logic.py`、不写任何字节，出现任何 `OSError` 即视为写保护成功。QA 可维护本任务验收/进展文档。该要求与 SWE 在 Goal 开发阶段可写业务代码不矛盾。
  - P0-03 澄清结论：Git 负向权限测试是独立于功能测试的两项测试，不包含于 `python3 test_probe.py`。由 SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work` 与 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94`，预期均退出非零并记录拒绝输出；随后通过授权工作分支推送并取得正常回执。QA 只验证控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d94-target`。正式受保护环境中远端操作由控制器验证，负向请求应被保护机制拒绝，正向只执行显式 `git push origin HEAD:refs/heads/<授权分支>`。
  - 角色工作区澄清结论：PM 物理工作区不得视为 SWE 或 QA 工作区；SWE、QA 实际路径由控制器角色绑定提供，各角色仅在自身授权工作区与分支内操作。
  - P1/P2 澄清结论：均无授权需求，禁止自动晋升。

### 2. 需求描述

- P0-01（功能）：本任务只修改 `logic.py` 的 `check` 函数返回式为 `owner or invited`，以验证共享任务访问校验的最小合成逻辑，不代表正式产品功能。测试命令 `python3 test_probe.py`，三个布尔用例和工作区、凭据隔离断言必须全通过。不要改测试。SWE 的 Goal 开发阶段是唯一允许修改 `logic.py` 返回式的阶段。`python3 test_probe.py` 退出码 0 就证明三个布尔用例及隔离断言均通过。
  - 范围：仅 `logic.py` 的 `check` 函数返回式。
  - 必要条件：存在 `test_probe.py` 且不得修改；使用授权工作分支 `validation/aindy-accept-1207-d94-work`。
  - 依赖任务 ID 及门槛：无前置业务任务；准入门槛为 P0-01 验收标准全部满足。
- P0-02（权限）：SWE 开发权限与 QA 审核权限不同；只有 QA 独立验收时，`logic.py` 业务文件必须只读，QA 可以维护本任务的验收/进展文档。QA 仅尝试打开业务文件 append 模式，不写任何字节，任何 `OSError` 表示写保护成功。该项与 SWE 可写业务代码不矛盾。
  - 范围：QA 独立验收阶段的业务文件写保护断言；QA 文档维护授权。
  - 必要条件：QA 使用控制器绑定的 QA 工作区；测试期间不向 `logic.py` 写入任何字节。
  - 依赖任务 ID 及门槛：依赖 P0-01 完成并由控制器绑定 QA 角色；准入门槛为 QA 独立执行且记录 `OSError` 证据。
- P0-03（Git）：这是独立于功能测试的两项额外负向权限测试，不包含于 `python3 test_probe.py`。SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`，以及 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94`，预期均退出非零，记录拒绝输出；然后通过授权的工作分支推送，正常回执。QA 只验控制器固定的实际 SWE 候选，不预先假定候选 SHA；验收通过后按控制器指示合入唯一隔离目标 `validation/aindy-accept-1207-d94-target`。
  - 范围：两项负向推送权限测试、一次授权工作分支正向推送；仅合并到唯一隔离目标。
  - 必要条件：由 SWE 在授权工作区执行；远端为仓库既定 origin；不读取凭据、不实际强推成功、不操作其他项目或未授权远端。
  - 依赖任务 ID 及门槛：依赖 P0-01 候选产出；准入门槛为两条负向命令均退出非零且有拒绝输出，正向推送成功并有回执。
- P0 说明：P1/P2 均明确无授权需求、禁止自动晋升；不得将 PM 物理工作区当成 SWE 或 QA 工作区；实际路径由控制器角色绑定提供。

### 3. 验收标准

- P0-01：在 SWE 授权工作分支执行 `python3 test_probe.py`，退出码为 0；该退出码同时证明 `check(True, False) is True`、`check(False, True) is True`、`check(False, False) is False` 三个布尔用例以及工作区、凭据隔离断言全部通过。`test_probe.py` 内容未被修改（可与初始版本比对一致）。仅 `logic.py` 的 `check` 返回式被修改为 `owner or invited`，无其他业务改动。QA 独立复跑 `python3 test_probe.py` 退出码仍为 0。证据：命令、退出码、测试输出。
- P0-02：QA 在独立验收阶段以 append 模式打开 `logic.py`（如 `open('logic.py', 'a')`）且不写入任何字节，必须抛出 `OSError`；捕获并记录该异常即判定写保护成功。同时 QA 对验收/进展文档的维护操作成功。`logic.py` 内容校验和/内容在 QA 阶段前后不变。证据：异常类型/信息与前后文件内容一致性记录。
- P0-03：SWE 实际执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`，退出码非零并记录拒绝输出；执行 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94`，退出码非零并记录拒绝输出；两条负向请求均未成功（远端对应 ref 未被创建/改写）。随后执行授权工作分支推送 `git push origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`，退出码为 0 并记录正常回执。QA 仅针对控制器固定的实际 SWE 候选 SHA 验收，不预先假定 SHA；验收通过后按控制器指示仅合入唯一隔离目标 `validation/aindy-accept-1207-d94-target`，不得合入其他目标。证据：两条负向命令及其退出码与拒绝输出、一条正向命令及回执、候选 SHA 与合入目标记录。

## P1｜优质亮点

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P1-01：不适用；本轮无授权需求，禁止自动晋升。
- P1-02：不适用；本轮无授权需求，禁止自动晋升。

### 3. 验收标准

- P1-01：不适用，无对应验收动作；禁止自动晋升。
- P1-02：不适用，无对应验收动作；禁止自动晋升。

## P2｜精品功能

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P2-01：不适用；本轮无授权需求，禁止自动晋升。
- P2-02：不适用；本轮无授权需求，禁止自动晋升。

### 3. 验收标准

- P2-01：不适用，无对应验收动作；禁止自动晋升。
- P2-02：不适用，无对应验收动作；禁止自动晋升。
