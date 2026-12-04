# D12-02 · 个人用量、积分和礼品卡 · 独立验收报告

## 第 1 轮 · 2026-12-04

**结论：固定候选 `76b210c60ee39167d683852ea799339d6e67156d` 通过全部必需验收判据，无 P0/P1 缺陷，可以合入目标主干 `selfhost`。**

### 固定版本与范围

| 项 | 值 |
|---|---|
| 固定候选 | `76b210c60ee39167d683852ea799339d6e67156d` |
| 源分支 | `codex/aindy-d12-goal-20261204` |
| 目标主干 | `selfhost` |
| PRD 判据 | 重复兑换只记账一次，显示余额与明细，不产生真实付款 |
| 验收方式 | 独立检出固定候选；离线账本测试 + 真实 Chromium 产品旅程 + 并发探针 + 受控反例 |

### 逐项验收结果

| 验收判据 | 实际结果 | 证据 | 结论 |
|---|---|---|---|
| 重复兑换只记账一次 | 同账号并发 8 次兑换同一合成码：1 次首次入账、7 次 `duplicate=true`，明细仅 1 条且 `entryId` 与首次相同 | 离线 `test_redeem_is_idempotent_for_the_same_account`；并发探针 fresh=1 duplicate=7 entries=1；Chromium `duplicateNotCredited=true` | 通过 |
| 显示余额与明细 | 兑换前 `0 积分`；首次兑换 `available=25`；重开页面后 `25 积分`、明细 1 条 `gift:C000000000000001` | Chromium `balanceBefore=0 积分`、`firstRedeem.available=25`、`balanceAfterReload=25 积分`、`detailRows=1 条` | 通过 |
| 不产生真实付款 | 账本无网络/支付/模型导入；产品旅程非回环请求 0 条、支付相关请求 0 条；兑换明细 `noRealPayment=true` | 离线 `test_module_has_no_network_or_payment_import`；Chromium `loopbackOnly=true`、`noPayment=true`、`requests=[]`、`payments=0` | 通过 |
| 受控反例 | 另一账号复用已领取码返回 `GIFT_CARD_ALREADY_CLAIMED`，余额 0、无新明细 | 离线 `test_other_account_cannot_reuse_an_claimed_code`；独立 CLI 交叉核验 | 通过 |
| 幂等/冲突/过期 | 重复灌卡计 duplicate、改动内容报 `CARD_CONFLICT`、过期报 `GIFT_CARD_EXPIRED`、用量幂等且余额一致 | 离线账本测试 10/10 | 通过 |

### 独立复现命令（相对路径）

- 离线账本测试：`python -m unittest discover -s selfhost/tests -p 'test_billing_ledger.py' -v` → `Ran 10 tests ... OK`
- 契约回归：`python -m unittest selfhost.tests.convergence_preview_contract -v` → `Ran 4 tests ... OK`
- 绑定回归：`python -B -c 'import os,sys,unittest;os.chdir("selfhost/chat");sys.path.insert(0,os.getcwd());unittest.main(module=None)' test_auth.ExpiryAndTransport.test_plain_smtp_is_limited_to_loopback_without_credentials` → `Ran 1 test ... OK`
- 真实 Chromium 旅程：`node selfhost/tests/billing_browser.mjs` → `result=PASS`，步骤 `start/login/entryLink/firstRedeem/duplicateNotCredited/detailRows/reload/loopbackOnly/noPayment` 全部 `true`

### 边界与反例

- 并发：8 路并行兑换同一码，`BEGIN IMMEDIATE` 串行化后仅 1 次入账，无重复扣减。
- 跨账号：已领取码对其他账号返回 409 `GIFT_CARD_ALREADY_CLAIMED`，余额 0，无新明细。
- 过期/未知码：返回 `GIFT_CARD_EXPIRED` / `GIFT_CARD_NOT_FOUND`，不记入账。
- 金额：0 或负值被 `CARD_INVALID` 拒绝；金额以 1e-9 整数保存，无浮点误差。
- 权限：`/api/billing/*` 需登录且 POST 需同源；未登录返回 403 `PAIRED_REQUIRED`。

### 缺陷

无 P0/P1。无 P2。

### 合入前状态

固定候选为源分支头，`selfhost` 为其祖先；合入差异 17 个文件，全部位于授权路径
（`selfhost/`、`docs/tasks/D12/D12-02/`）。工作区干净。

## 合入记录 · 2026-12-04

| 项 | 值 |
|---|---|
| 固定候选 | `76b210c60ee39167d683852ea799339d6e67156d` |
| 源分支 | `codex/aindy-d12-goal-20261204` |
| 目标主干 | `selfhost` |
| 合入提交（selfhost） | `e1f5507785a7c8970b8be776b90696e9f759708b` |
| 合入方式 | `--no-ff` 合并固定候选，保留候选 SHA |
| 回归 | 绑定回归 1 项通过（`test_auth.ExpiryAndTransport...`）；合入差异 17 文件均在授权路径 |
| 远端核实 | `refs/heads/selfhost` 读回 `e1f5507785a7c8970b8be776b90696e9f759708b` |

固定候选已正式合入目标主干，远端读回一致，**验收结论为 accepted**。
