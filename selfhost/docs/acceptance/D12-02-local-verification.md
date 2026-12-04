# D12-02 本地开发自测：个人用量、积分和礼品卡（M07）

日期：2026-12-04。候选提交 SHA 见本轮 PROGRESS.md。本文是开发候选的本地自测记录，
不是独立验收报告；独立验收由总控按原矩阵执行。

## 验收判据映射

| 原始判据 | 本地证据 | 结果 |
| --- | --- | --- |
| 重复兑换只记账一次 | 同账号连续兑换同一合成码两次：第二次 `duplicate=true`，`entryId` 与首次相同，明细仍为 1 条 | 通过 |
| 显示余额与明细 | 兑换前余额 `0`；首次兑换后 `available=25`；重开页面仍为 `25 积分`，明细显示一条 `gift:C000000000000001` | 通过 |
| 不产生真实付款 | 账本无支付/网络/模型依赖；Chromium 旅程记录到非回环请求 0 条、支付相关请求 0 条；兑换明细 `noRealPayment=true` | 通过 |
| 受控反例 | 另一账号复用已领取码返回 `GIFT_CARD_ALREADY_CLAIMED` 且余额为 0；过期码返回 `GIFT_CARD_EXPIRED` 且不记入账 | 通过 |

## 测试执行

合成礼品卡：`C000-0000-0000-0001`，面额 `25.00 CNY`，`PROMOTIONAL`，领取截止
`2027-12-31T00:00:00Z`，有效 365 天。没有真实账号、支付、凭证或外部服务。

1. 账本离线测试（10 项）：

   ```sh
   python -m unittest discover -s selfhost/tests -p 'test_billing_ledger.py' -v
   ```

   结果：`Ran 10 tests ... OK`。覆盖首次兑换、同账号重复、跨账号拒绝、过期、
   购买卡永久有效、灌卡幂等/冲突、用量幂等/冲突/余额、CLI 错误形状、无网络导入。

2. 真实 Chromium 面板旅程：

   ```sh
   node selfhost/tests/billing_browser.mjs
   ```

   结果：`{"ok":true,...}`，步骤全部为 true：`start`、`login`、`entryLink`、
   `firstRedeem`、`duplicateNotCredited`、`detailRows`、`reload`、
   `loopbackOnly`、`noPayment`。

   关键观测：

   | 观测 | 值 |
   | --- | --- |
   | 兑换前余额 | `0 积分` |
   | 首次兑换 | `duplicate=false`，`credit.state=APPLIED`，`credit.amount=25`，`available=25` |
   | 第二次兑换 | `duplicate=true`，`available=25`，`entryId=entry-88849da18b7e4415`（与首次相同） |
   | 明细行数 | `1`（`gift:C000000000000001`） |
   | 重开页面后余额 / 明细 | `25 积分` / `1` 条 |
   | 非回环请求 / 支付相关请求 | `0` / `0` |

   余额响应同时校验：`scale=9`，`plan+purchased+promotional == available`，
   `observedAt` 为 RFC 3339 UTC。

## 设备与依赖

- 预览服务经正常 `preview-release init/start` 启动，主页面出现「计费与账号」
  入口后进入 `/billing`；没有直接调用内部模块替代产品入口。
- Chromium 使用本机无头浏览器；测试临时目录位于本轮 `TMPDIR`，结束后不保留
  账本或截图。
- 未验证：真实支付/订阅/退款、真实用户数据、移动端渲染、区域差异；这些属于
  相邻任务，不在 D12-02 本行范围内。
