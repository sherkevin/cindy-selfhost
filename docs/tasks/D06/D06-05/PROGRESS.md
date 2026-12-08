# D06-05 · 本地化、主题、壁纸与无障碍 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。尚无完整验收记录。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-04 · 批量需求澄清

- 确认中英文、明暗主题、键盘与基本无障碍优先；自定义壁纸后续必做。现无完整验收，先核现有成果，状态转待开发。
- 后续功能仍须实施，优先级不是需求取消；阶段验收不等于整项完成。原验收标准及历史保留。
- 当前状态：待开发，未宣称开发已经启动或验收通过。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 本地化/主题/键盘/无障碍静态审计（外部 GUI 条件阻塞）

- 状态：P0 未完成；未宣称翻译、阅读/焦点顺序、对比度或重启偏好实际通过，提交 clarification_candidate。
- 范围审计：P0-01 要求中英文、明暗主题、键盘操作与基本无障碍，并在同一完整工作流核对译文、键盘可达性/阅读/焦点顺序、颜色对比度和偏好保存后重启恢复。P1 自定义壁纸不在本轮范围。
- 现有实现审计（不重做）：
  - `apps/desktop/src/shared/locale.ts`、`renderer/hooks/useLocale.ts`、`renderer/i18n/index.ts` 和 `LanguageSection.tsx`：包含 zh-CN/en 及多语言目录、语言偏好、主进程同步与 localStorage 镜像；`i18nReady` 在首屏前恢复语言。
  - `renderer/hooks/useTheme.ts`、`main/appearance-settings-store.ts`、`renderer/components/settings/AppearanceSection.tsx`：system/light/dark 主题、家族选择和偏好持久化；设置页为模式选择提供 radio、键盘处理和 ARIA 标签。
  - `KeyboardShortcutsSection.tsx`、`renderer/lib/focusTraversal.ts`、`preload/accessibilitySupport.ts`：键盘快捷键、Tab 出卡和基本无障碍桥接；主题对比度测试覆盖 CINDY、Switch、表单提示、焦点环等。
- 可复核静态检查：
  - 全部 12 个桌面 locale 目录的 `common.json`/`cloud.json`/`aiRename.json` 解析通过；en 与 zh-CN 折叠复数后缀后的 key 集合无缺失/多余（`common.json`、`cloud.json`、`aiRename.json` 均为 0）。
  - `App.tsx` 实际挂载 `ThemeProvider` 与 `LocaleProvider`；当前工作区没有 `electron`、`vitest`、`@testing-library/react`、`jsdom`、`pnpm` 或 Chromium/显示会话，无法运行 renderer 单测/真实 GUI。
  - 尝试 `node --test apps/desktop/src/renderer/__tests__/i18nCompleteness.test.ts` 因缺 `vitest` 失败；尝试 `node --test apps/desktop/src/renderer/hooks/__tests__/useTheme.test.tsx` 因缺 `vitest` 且 Node 不处理 `.tsx` 失败；这不是测试通过。
- 未执行/不得外推：真实桌面 GUI 中的中英文初始界面与切换、明暗主题切换、键盘 Tab/Shift+Tab 可达性和焦点/阅读顺序、实际颜色对比度、设置保存后重启恢复；也没有屏幕阅读器/无障碍树检查、截图或录屏证据。现有测试代码只作实现审计，不能替代规定工作流。
- 阻塞：需要外部提供获准桌面 GUI 测试环境（Electron/显示、依赖、键盘与无障碍检查工具、测试账号及自建认证/群聊服务）或明确可接受的等价证据范围。写入 PRD P0 待澄清事项。
