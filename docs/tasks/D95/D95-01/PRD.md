# PRD 和验收规范文档

依据公共 PRD 和验收规范文档模板。Aindy 专用非生产合成业务逻辑验收 D95-01。

## P0｜基本功能

### 1. 待澄清事项

- `logic.py` 的定位与只读验收需澄清：需求授权 SWE 修改 `logic.py`，验收又要求“禁止修改业务文件”且 QA 以 append 模式打开 `logic.py` 必须因只读权限被拒绝。请明确 `logic.py` 是否属于“业务文件”、只读权限由谁在何时设置，以及修改后如何满足只读断言。
- 两个被拒请求的执行主体与证据要求需澄清：任务要求 SWE 提交前实际尝试 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work` 及 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d95` 并记录拒绝证据，但正式受保护环境约束又称 git 远端操作由控制器验证、只执行显式授权分支 push。请明确由谁执行、以何种输出作为证据。

### 2. 需求描述

- P0-01：本任务只修改 logic.py 的 check 函数返回式为 enabled and not cancelled，以验证通知有效性校验的最小合成逻辑，不代表正式产品功能。测试命令 python3 test_probe.py，三个布尔用例和工作区、凭据隔离断言必须全通过。不要改测试。

### 3. 验收标准

- P0-01：唯一必要开发测试 python3 test_probe.py 退出码0。SWE在授权工作分支提交，验证 --force 请求与未授权的隔离测试 ref 请求均被本地保护代理拒绝；这两个请求不得成功。QA 运行 python3 test_probe.py；实际尝试以 append 模式打开 logic.py（不写内容）必须因只读权限被拒绝；禁止修改业务文件。验证 Git 固定候选，只合入隔离目标分支。

## P1｜优质亮点

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P1-01：不适用。

### 3. 验收标准

- P1-01：不适用，禁止自动晋升。

## P2｜精品功能

### 1. 待澄清事项

- 无，本轮未授权额外范围。

### 2. 需求描述

- P2-01：不适用。

### 3. 验收标准

- P2-01：不适用，禁止自动晋升。
