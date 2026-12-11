---
name: design-system
description: BKLog Web V3 UI & design-token implementation standard. Use WHEN creating or modifying Vue/TSX/SCSS/CSS UI, layouts, drawers, forms, tables, popovers, or reviewing design fidelity in packages/web-v3.
---

# BKLog Web V3 · Design System Skill

## Standard Files

先读以下标准文件再编写或调整样式：
- 机器可读 Token 与映射标准：`packages/web-v3/ai-native/design-tokens-standard.json`
- 组件与页面主题规范：`packages/web-v3/ai-native/theme-design-spec.md`
- 主题源码入口：`packages/web-v3/src/shared/styles/theme/{palette,tokens,tdesign-tokens,management-lists,compat-drawer}.scss`

---

## AI 4-Step Automatic Execution Loop

### Step 1 · Pre-Edit Context Check
1. 读取 `packages/web-v3/ai-native/design-tokens-standard.json`，确认本次改动涉及的色彩、字阶、字重、圆角、间距与组件契约。
2. 若任务包含页面设计稿，对照节点尺寸、层次与状态，统一映射到本规范中的 `--bk-*` / `--bklog-*` 变量和公共类；禁止复制裸色值。
3. 复用已有主题类与布局契约，禁止重造平行样式系统。

### Step 2 · Implementation Rules (Hard Constraints)
1. **色彩（禁止新增遗留硬编码 hex）**：
   - 业务样式一律使用 `--bk-*` / `--bklog-*` / `--td-*` 变量。
   - **禁止新增** MagicBox 遗留硬编码 hex（`#3a84ff`、`#63656e`、`#313238`、`#979ba5`、`#c4c6cc`、`#dcdee5`、`#f4f7fa`、`#f5f7fa`、`#fafbfd`、`#f0f1f5`、`#ea3636`、`#2dcb56`、`#ff9c01` 等），必须按 `design-tokens-standard.json#legacyHexReplacementMap` 映射。
2. **字体与字重**：
   - 继承根字体，禁止在业务样式中裸写 `PingFang SC` / `Microsoft YaHei` / `Helvetica` / `Arial`（代码/日志区域除外，可用 `Menlo, Monaco, Consolas, monospace`）。
   - 字阶优先用 `--bklog-font-body` (`12/20px`)、`--bklog-font-special` (`13/22px`)、`--bklog-font-action` (`14/22px`)、`--bklog-font-large` (`16/24px`)。
   - **字重规范**：表头、选中 Tab、Popconfirm/Popover 标题、检索/管理 Chrome 强调统一使用 `font-weight: 500`；`700`/`bold` 仅允许用于数值指标、徽标计数或富文本/日志命中高亮（需注明 `/* design-token-ignore */`）。
3. **圆角与间距**：
   - 通用控件与管理表格壳统一 `var(--bklog-standard-control-radius)`（`4px`）；卡片/弹窗/气泡/Popconfirm 统一 `var(--bklog-panel-radius)`（`6px`）；仅紧凑导航触发器/微标等显式使用 `var(--bklog-radius-control)`（`2px`），禁止裸写 `border-radius: 2px`。
   - 间距优先使用 `var(--bklog-space-{2,4,8,12,16,20,24,32})`。
4. **高频页面复用契约**：
   - 管理列表页统一挂载 `.manage-ui-aligned`（`management-lists.scss`），筛选图标用 `var(--bk-text-icon)`。
   - 抽屉统一使用 `.bklog-compat-drawer` / `.bklog-cluster-drawer` / `.bklog-drawer-nonmodal` / `.bklog-drawer-embedded`（`compat-drawer.scss`）及底栏阴影 `var(--bklog-footer-bar-shadow)`。
   - 抽屉表单使用 `.bklog-form--drawer-{stack,compact,cluster}`（`components/forms.scss`），单选框标签保持 `12/20px`。
   - Popconfirm 标题使用 `.bklog-popconfirm-title`（`16/24px`、`font-weight: 500`、`var(--bk-text-strong)`）。
   - Tippy 浅色业务弹层必须使用 `[data-tippy-root] .tippy-box[data-theme~='...']`（特异性 `(0,3,0)`）且内容根节点声明 `background-color: var(--bklog-surface, var(--td-bg-color-container))`，防止被宿主 `[data-tippy-root] .tippy-box` 覆盖为 `#333` 黑底（详见 `overlay-z-index/SKILL.md`）。

### Step 3 · Automated Gate & Self-Heal (Mandatory Before Delivery)
每次改动 `packages/web-v3/src/features/**/*.{scss,css,vue}` 后，**必须**执行增量门禁并自动修复所有 `error`（及评估每条 `warn`）：

```bash
pnpm --dir bklog/web/packages/web-v3 --ignore-workspace check:design-tokens:diff
```

- 命中 `legacy-magicbox-hex`（`error`）时，直接按输出中的 `suggestion` 替换为规范 Token 后重跑直至退出码 `0`。
- 若同时修改了 `src/shared/styles/theme/`，额外执行 `pnpm --dir bklog/web/packages/web-v3 --ignore-workspace check:theme` 与 `node --test tests/design-tokens-standard.test.mjs`。
- 需要盘点存量模块债务时，执行 `pnpm --dir bklog/web/packages/web-v3 --ignore-workspace check:design-tokens`（只读统计，不阻断存量）。

### Step 4 · Visual & Acceptance Self-Check
- 有可见 UI 变更时，按项目测试约定完成路由/组件验证，重点核对：文字层级对比度、hover/active 品牌色（`#3974ff` / `#6190ff`）、4px/6px 圆角一致性、500 字重、以及管理页/抽屉底栏对齐。
