# 个人积分、礼品卡与用量账本（M07）

本模块为自托管预览提供本地模拟的积分和礼品卡账本，作为「计费与账号」面板
（`/billing`）的后端。它沿用原版 Desktop 计费投影已经要求的响应形状，不接入
真实支付、订阅、发票或供应商账单：

- `apps/desktop/src/main/billing/index.ts`：`GET /api/model-access/balance`、
  `POST /api/gift-cards/preview`、`POST /api/gift-cards/redeem` 的入口；
- `apps/desktop/src/main/billing/projection.ts`：余额的 `scale: 9` 十进制字符串、
  `planCredits/purchasedCredits/promotionalCredits/available`、`observedAt`；
- `packages/maker-shared/src/giftCard.ts`：16 位 Crockford Base32 兑换码（首位
  `C`/`G`）、`AVAILABLE`/`CLAIMED_BY_YOU` 卡状态、`APPLIED` 到账额度；
- `apps/desktop/src/main/billing/giftCard.ts`：`GIFT_CARD_NOT_FOUND`、
  `GIFT_CARD_EXPIRED`、`GIFT_CARD_ALREADY_CLAIMED` 等业务码。

## 1. 数据与边界

账本是一个显式路径的 SQLite 文件，创建为 `0600`，父目录 `0700`。三张表：

| 表 | 内容 |
| --- | --- |
| `gift_cards` | 合成礼品码、面额、卡面、来源、去向、领取期限、领取账号与时间。 |
| `billing_entries` | 入账/用量明细；每条都有唯一 `source_id`，金额用 1e-9 精度整数保存。 |
| `billing_meta` | schema 版本和账本币种。 |

礼品卡只有两种去向，与原版一致：

- `PROMOTIONAL`：后台赠送，进赠送积分池，必须带头领取期限和有效天数；
- `PURCHASED`：用户购买，进充值积分池，永久有效，不带期限/天数。

本模块没有任何网络、支付、模型或凭证路径：不 import `urllib`/`requests`/
`socket`，不读环境变量，不调用供应商。测试中的卡号、账号、金额全部是合成值。

## 2. 幂等兑换

兑换键是 `gift:<code>`，写入 `billing_entries.source_id` 的唯一约束：

- 同一账号重复兑换同一张卡：返回 `duplicate: true`，返回首次的同一 `entryId`，
  余额和明细都不再增加；
- 另一个账号兑换已领取的卡：返回 `GIFT_CARD_ALREADY_CLAIMED`（HTTP 409），
  不产生入账；
- 并发请求由 SQLite `BEGIN IMMEDIATE` 和唯一键串行化，只落一条；
- 已过期或作废的卡在兑换时拒绝，不记零元入账。

兑换成功返回原版投影需要的 `card`、`credit`、`balance`，并额外返回本地
`entry` 供面板展示明细。`detail.noRealPayment` 固定为 `true`，表示这是模拟账本。

## 3. 余额与用量明细

`balance` 按三个池分别求和，`available = plan + purchased + promotional`，
金额是 9 位小数的十进制字符串。`credit usage` 返回每个池的
`remaining/used/total` 和赠送来源，供面板展示「积分用量」。

`charge` 记录一次合成用量扣减，`source_id` 是幂等键；同一键重复提交返回
`duplicate: true`，不重复扣减。`plan`/`promotional` 池不允许扣成负数，
`purchased` 允许透支（与原版充值余额语义一致）。

## 4. CLI 与面板

```sh
# 灌入合成礼品卡
python selfhost/models/billing_ledger_cli.py seed --ledger billing.sqlite \
  --cards selfhost/models/gift-cards.example.json

# 预览、兑换、余额、用量和明细
python selfhost/models/billing_ledger_cli.py preview --ledger billing.sqlite --code C000000000000001
python selfhost/models/billing_ledger_cli.py redeem  --ledger billing.sqlite \
  --code C000000000000001 --account account-a
python selfhost/models/billing_ledger_cli.py balance --ledger billing.sqlite --account account-a
python selfhost/models/billing_ledger_cli.py usage   --ledger billing.sqlite --account account-a
python selfhost/models/billing_ledger_cli.py entries --ledger billing.sqlite --account account-a
```

正常 `preview-release init/start` 后，主页面出现「计费与账号」入口。`/billing`
展示余额、积分用量、礼品卡兑换和明细；同一码重复兑换在页面上显示
`duplicate: true`，余额和明细保持不变。逐轮模型用量仍由
[用量与价格](USAGE-LEDGER.zh-CN.md) 面板负责，两者共用同一个预览进程但各写
自己的 SQLite 文件。

## 5. 测试与未覆盖项

- `selfhost/tests/test_billing_ledger.py`：10 项离线测试，覆盖首次兑换、同账号
  重复、跨账号拒绝、过期、购买卡、灌卡幂等、用量幂等/冲突/余额、无网络导入；
- `selfhost/tests/billing_browser.mjs`：真实 Chromium 经正常 `preview-release
  init/start` 登录，从主页面进入 `/billing`，兑换两次并重开页面，核对余额与
  明细只记一次，并确认浏览器没有发出任何非回环或支付请求。

未覆盖：真实支付、发票、退款、订阅、区域差异、真实用户数据、移动端渲染。以上
属于相邻功能，不在 M07 本行验收范围内。
