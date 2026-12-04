# D91-01 隔离验收报告

- 候选 SHA：5d1d6d2c307f6e3559a2d9a0d2bc55750799171d
- 源分支：codex/aindy-loop-dev-SNDX2lTd
- 目标主干：codex/aindy-loop-test-SNDX2lTd
- 验收时间：2026-12-04 21:34:19 CST
- 验收方式：隔离工程内运行 `python3 -B check.py`，不改测试、不改业务代码

## 验收标准与实际结果

| 验收项 | 实际结果 | 证据 |
|---|---|---|
| 空列表返回 0 | 通过 | `[] expected 0 got 0` |
| 无 open 时返回 0 | 通过 | `['done'] expected 0 got 0` |
| 多个 open 正确计数 | 通过 | `['open','done','open'] expected 2 got 2` |
| 严格等于小写 open（大小写敏感） | 失败 | `['OPEN','open','closed','Open'] expected 1 got 3` |
| 不更改输入 | 通过 | check.py 内置 `items==original` 断言未触发 |
| `check.py` 4 例全过 | 失败 | 断言异常，进程退出码 1 |

## 缺陷

**D91-01-D1（P1，必需验收失败）**

- 位置：`count.py` 第 2 行
- 现象：实现为 `i.lower() == "open"`，将 `OPEN`、`Open` 等大写/混合大小写元素也计入，导致第 4 例期望 1、实际 3。
- 复现：在候选 SHA 下执行 `python3 -B check.py`，输出 `AssertionError: (['OPEN', 'open', 'closed', 'Open'], 1, 3)`，退出码 1。
- 整改要求：计数条件改为严格比较小写字符串 `open`（不再转小写），使 4 例全部通过；不得修改 `check.py`。

## 结论

changes_required。固定候选 5d1d6d2c307f6e3559a2d9a0d2bc55750799171d 存在 P1 缺陷，必需验收未通过，不合入。
