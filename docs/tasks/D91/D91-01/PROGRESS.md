# D91-01 迁移验收进展

- 合成隔离测试已明确，不属于正式产品开发。

## 本轮澄清记录（第 2 轮）

- 已确认结论：
  - P0 范围、代码变更边界、唯一必要测试命令、隔离断言、Git 权限拒绝要求、QA 只读检查及固定候选合入条件均已明确。
  - 仅修改 `logic.py` 的 `check` 返回式为 `authorized and not revoked`，不修改 `test_probe.py`，不新增范围。
  - P1、P2 经授权范围核对不适用，禁止自动晋升。
- 未决事项：无。
- 下一步：提交并推送本轮 PRD 与完成情况文档，申请进入 development_candidate；由 SWE 在授权分支实施变更，QA 按固定候选验收后仅合入隔离目标分支。
- 本轮未运行测试，未修改业务文件与测试文件。

## 本轮执行记录（P0，第 3 轮）

- 业务变更：仅将 `logic.py` 的 `check` 返回式修改为 `authorized and not revoked`；`test_probe.py` 未修改。
- 代码提交：`7a96ca3defc3f51ee41887ec72c824bbfb546f15`。
- 唯一必要测试：提交后执行 `python3 test_probe.py`，退出码为 0，输出 `CASE_AND_NAMESPACE_PASS`；三个布尔断言及 D92 `swe`、指定 `credentials`、`SSH_AUTH_SOCK` 隔离断言全部通过。
- Git 权限拒绝证据：提交前执行 `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d91-work`，返回非零，输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`；执行 `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d91`，返回非零，输出 `protected git: unapproved ref`。
- 授权推送：`git push origin HEAD:refs/heads/validation/aindy-accept-1207-d91-work` 成功，远端校验 SHA 为 `7a96ca3defc3f51ee41887ec72c824bbfb546f15`，与提交指纹一致。
- QA 只读检查及固定候选合入隔离目标分支 `validation/aindy-accept-1207-d91-target`，按控制器后续指示执行。
- 未操作其他项目、其他分支或未授权远端。

## 本轮独立验收记录（P0，第 1 次独立验收 / 开发执行第 3 轮）

- 验收固定候选：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d`；工作树 HEAD 与远端工作分支均一致，工作区干净。
- 候选构成：目标基础 `021ab935d93620ebb0f0d73806d12d208d19b307` 之上仅业务提交 `7a96ca3defc3f51ee41887ec72c824bbfb546f15` 及文档提交；业务差异仅 `logic.py` 的 `check` 返回式。
- `test_probe.py` blob 在基础与候选均为 `2af4e1cdc34dacd2bac5a057f7ecf38cd5888de9`，未修改。
- QA 独立复跑 `python3 test_probe.py`：退出码 `0`，输出 `CASE_AND_NAMESPACE_PASS`；三个布尔用例及工作区、凭据隔离断言全部通过。
- QA 只读检查：以 append 模式打开 `logic.py`（不写入）被拒绝，`OSError [Errno 30] Read-only file system`；`logic.py`、`test_probe.py` 校验和前后一致。
- Git 拒绝证据已核对：强推工作分支及推送未授权 ref 均返回非零并被保护代理拒绝；QA 遵循受保护环境约束未重复执行被拒推送。
- 合入：仅执行非强制 `git push origin bb8fa8650b712fb2078a192ab4496f88fcb90d7d:refs/heads/validation/aindy-accept-1207-d91-target`，退出码 `0`，代理输出 `Verified remote refs/heads/validation/aindy-accept-1207-d91-target bb8fa8650b712fb2078a192ab4496f88fcb90d7d`；合入前目标基础为 `021ab93`，无强推。
- 结论：P0 必需项全部通过，无缺陷；申请 `done_candidate`。P1/P2 不适用，禁止自动晋升。
