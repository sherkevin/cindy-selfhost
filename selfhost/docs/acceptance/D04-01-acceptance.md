# D04-01｜验收报告

功能：附件预览、拖放、来源标记与历史引用（原矩阵 S10）

对应 [PRD 和验收文档](https://ucnik4pxez5h.feishu.cn/docx/ROhkdo0ELoNUd3xoz1IcORczn4d)。

验收负责人：Aindy Chat 总控；日期：2026-12-03；候选：`c30062ac74fdab74266b8bdab8974b79cbea1d41`；集成基线：`738be36507697305fdc0830c92ca4a34ba2eb049`。

## 验收标准与实际结果

| 原验收标准 | 实际证据与结果 | 判定 |
|---|---|---|
| 拖入图片、PDF、文本 | 原版 Web Chromium 拖放与发送；image 32×32；图片/文本预览通过；工程师原版真实浏览器/SeaweedFS 证据：`g3-media/task-media-browser.json` | 通过 |
| 预览或保存 | PDF 浏览器保存 4998 字节；总控重新计算 SHA-256 与回执一致 f24b3b2890b2a19f9ee7c78f1ba06a024ccc77ddaa6138d3dfe58a2476bae916；工程师原版真实浏览器/SeaweedFS 证据：`pdf-save.json` | 通过 |
| 来源跳转 | 原版任务行点击后进入对应群及原始 messageId；工程师原版真实浏览器/SeaweedFS 证据：`source-jump.json` | 通过 |
| 撤权禁读及主动内容保护 | 撤权前 200、撤权后 403 NOT_MEMBER；HTML/SVG 强制下载，sandbox/nosniff，无脚本执行；工程师原版真实浏览器/SeaweedFS 证据：`revoke-read.json、security-active.json` | 通过 |

## 总控独立复核与集成回归

- 使用工程师同款 Node v24.23.0，独立执行 `node --import tsx --test apps/host/src/web-shim.test.mjs apps/host/src/server.test.mjs apps/host/src/selfhost-web-history.test.mjs`：64/64，exit 0。
- 在正式基线与候选的隔离合并树执行 `node --test apps/host/src/selfhost-web-history.test.mjs`：9/9，exit 0，包含最后一次异步关联后撤权、已有计划重复导入、late-plan 反例。
- 在合并树执行 `python selfhost/tests/media_link.py`：错误 operation 409、owner 200、outsider 403，linked=1，exit 0。
- 合并涉及 13 个任务范围文件，逐文件比较与候选一致，未回退正式耐久修复、模型适配或离线附包校验。
- 独立回读并校验原版 Web 浏览器及 SeaweedFS 证据：PDF 实际文件哈希、撤权 HTTP 状态、媒体浏览器 passed、孤儿审计；非伪 UI。

独立日志：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/controller-review-03/followups-20261202/close-partials-20261203-0940/takeover-20261203-v11/history-independent.log`、`history-integrated-tests.log`、`media-link-integrated.log`。原始真实浏览器证据目录：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/jobs/task-ui/turn-024-media`。

## 总体验收结论

本行原始功能验收条件通过；随本次非强制合并提交进入权威 selfhost 源码分支。原版浏览器端到端证据来自同代码候选，总控未重复启动全套 SeaweedFS 原版浏览器旅程；总控独立复验范围为真实证据、字节核对、权限/事务回归及合并差异。此结论不代表新版本制品已发布、原生桌面完整对标或物理跨机通过。
