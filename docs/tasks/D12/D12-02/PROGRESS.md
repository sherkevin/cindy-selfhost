# D12-02 · 个人用量、积分和礼品卡 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待开发。尚无完整验收记录。
- 核对已有实现和测试，再补齐尚未通过的验收项。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。

## 2026-12-04T14:03:42Z · 候选交付

- 实际成果：完成 M07 本地模拟计费账本与「计费与账号」面板。合成礼品卡兑换按
  `gift:<code>` 唯一来源键幂等入账；同账号重复兑换返回 duplicate 且余额、明细
  不再增加；另一账号复用已领取码返回 `GIFT_CARD_ALREADY_CLAIMED`；支持
  `plan/purchased/promotional` 三池余额、积分用量与明细。面板从正常
  `preview-release init/start` 主页面进入 `/billing`，展示余额、用量、兑换和
  明细；账本无支付、网络、模型或凭证路径。
- 剩余工作：无开发遗留。独立验收由总控按原矩阵执行；真实支付、订阅、退款、
  移动端渲染和区域差异属于相邻功能，不在本任务范围。
- 关键决策：复用上游 Desktop/共享包已有的余额与礼品卡响应形状（`scale:9`、
  `AVAILABLE`/`CLAIMED_BY_YOU`、`APPLIED`），不新增依赖；账本单独落
  `runner/billing/billing.sqlite`，与 S08 用量账本分开；所有金额用 1e-9 整数
  保存，避免浮点误差。
- 阻塞：无。
- 候选完整代码 SHA：`bcb25b6eb318ad4cf9288a2a7e450bcb798b1fe5`
- 测试证据：账本离线测试 10/10 通过（幂等兑换、跨账号拒绝、过期、购买卡、灌卡
  幂等/冲突、用量幂等/冲突/余额、CLI 错误形状、无网络导入）；真实 Chromium
  产品旅程 PASS，步骤 start/login/entryLink/firstRedeem/duplicateNotCredited/
  detailRows/reload/loopbackOnly/noPayment 全部为 true。兑换前 `0 积分`，首次
  兑换后 `available=25`；第二次 `duplicate=true`、`entryId` 相同、`available=25`；
  重开页面仍为 `25 积分`、明细 1 条；非回环请求 0 条、支付相关请求 0 条。
- 可复核证据：
  [本地开发自测](../../../../selfhost/docs/acceptance/D12-02-local-verification.md)；
  代码见候选 SHA 中的 `selfhost/models/billing_ledger.py`、
  `selfhost/deploy/billing.html`、`selfhost/tests/test_billing_ledger.py`、
  `selfhost/tests/billing_browser.mjs`。

## 2026-12-04 · 独立验收

- 固定候选 `76b210c60ee39167d683852ea799339d6e67156d` 通过 D12-02 全部必需判据：
  重复兑换只记账一次、显示余额与明细、不产生真实付款；受控反例（跨账号拒绝、过期）
  符合预期。
- 独立证据：离线账本测试 10/10、契约回归 4/4、绑定回归 1/1、真实 Chromium 旅程
  PASS（`duplicateNotCredited`/`detailRows`/`reload`/`loopbackOnly`/`noPayment`
  均为 true），并发 8 路仅 1 次入账。
- 结论：无 P0/P1 缺陷，合入目标主干 `selfhost`。详见[独立验收报告](ACCEPTANCE.md)。

### 合入完成

- 目标主干 `selfhost` 已合入固定候选，合入提交 `e1f5507785a7c8970b8be776b90696e9f759708b`。
- 绑定回归通过，合入差异 17 文件均在授权路径；远端 `refs/heads/selfhost` 读回一致。
- 结论：accepted。详见[独立验收报告](ACCEPTANCE.md)。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：已完成；迁移候选状态：P0 已完成。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- P0 证据：原完整验收记录与正式主干证据已核对；正式主干 bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5。仅迁移有效历史证据，不宣称本次执行新产品测试，未获得 P1/P2 验收。
- https://github.com/sherkevin/cindy-selfhost/blob/be2203c6d03c161e705c1633a65782a6275893bf/docs/tasks/D12/D12-02/ACCEPTANCE.md
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。
