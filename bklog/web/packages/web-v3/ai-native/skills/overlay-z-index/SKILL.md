---
name: overlay-z-index
description: BKLog Web V3 unified overlay / popup / z-index management. Use WHEN creating or modifying Dialog、Drawer、Popup、Popover、Tippy、IP 选择器、下拉、Message、Notification，或排查浮层被遮挡 / 叠层错乱 / z-index 写死问题。
---

# BKLog Web V3 · Overlay & Z-Index Skill

防止业务或第三方控件写死静态 `z-index`，导致后开弹层被先开 tippy/下拉压住。V3 已有统一弹出管理，新浮层必须接入，不得平行造一套层号。

## Source of Truth

| 职责 | 路径 |
| --- | --- |
| 分层常量 + DOM watcher | `packages/web-v3/src/shared/global/overlay/z-index-manager.js` |
| 弹出栈 / Esc / 互斥 / 锚点 | `packages/web-v3/src/shared/global/overlay/overlay-registry.js` |
| 业务 API 出口 | `packages/web-v3/src/shared/global/overlay/index.ts` |
| CSS 分层变量与 TDesign/vendor 兜底 | `packages/web-v3/src/shared/styles/theme/overlay.scss` |
| Tippy 适配 | `packages/web-v3/src/shared/global/overlay/adapters/tippy-adapter.ts` |
| Dialog 适配 | `packages/web-v3/src/shared/global/overlay/adapters/dialog-adapter.ts` |

---

## Layer Model（地板，不是固定值）

```text
页面布局：BASE(1) … FLOAT_FIXED(200)
浮层起点：DROPDOWN(2000) → DRAWER(2500) → DIALOG(3000)
提示层：MESSAGE(5000+) 始终高于普通浮层计数
```

对应 CSS：`--bklog-z-dropdown` / `--bklog-z-drawer` / `--bklog-z-dialog` / `--bklog-z-message`。

运行时元素级动态层号写入 `--bklog-el-z`（或内联 `z-index`）。**层号是地板 + 单调递增**：每次打开必须 `nextLayerZIndex` / Registry `open`，禁止业务写死 `2000` / `3000` / `9999` / `99999`。

---

## AI 4-Step Execution Loop

### Step 1 · Pre-Edit Context Check

1. 判断浮层类型：`DROPDOWN`（下拉/tippy/popup） / `DRAWER` / `DIALOG` / `MESSAGE`。
2. 确认是否已有同场景适配器：`createOverlayTippy`、`useDialogVisible`、`useOverlayZIndex`、`bindDialogToOverlay`、`useOverlay`。
3. 若引入第三方弹层（如 `@blueking/ip-selector-vue3`），检查其是否写死 `style.zIndex`；写死值若等于 DROPDOWN 地板（`2000`）或 CSS 默认 `1000`，必须纳入 watcher 或主题兜底。

### Step 2 · Implementation Rules（Hard）

1. **禁止业务写死高层 z-index**  
   - 禁止：`z-index: 9999` / `99999` / `100000` / 随意大于 `MESSAGE` 的魔法数。  
   - Registry 规则 `R7_ZINDEX`：只从 `window.__bk_zIndex_manager` 或 `overlayRegistry.open()` 取下一层。

2. **优先走统一 API**  
   - Tippy / 检索建议：`createOverlayTippy` / `createRawTippyOverlay`（`zIndex` 省略，由 adapter 在 `onShow` 分配）。  
   - 受控 Dialog：`useDialogVisible` 或 `bindDialogToOverlay`（Esc/遮罩关闭必须回写父 visible）。  
   - 仅需层号：`useOverlayZIndex(visible, 'DIALOG'|'DRAWER'|'DROPDOWN')` 或 `allocateOverlayZIndex(layer)`。  
   - 通用栈：`useOverlay({ id, type, group, parentId, hide })`，`onUnmounted` 必须 `dispose`。

3. **CSS 只写分层变量，不写业务魔法数**  
   - 布局/局部：`var(--bklog-z-sticky)` 等低层变量。  
   - 浮层兜底：`z-index: var(--bklog-el-z, var(--bklog-z-dialog))`（或对应 dropdown/drawer/message）。  
   - 新 TDesign / vendor 根节点若未在 watcher 选择器内，先扩 `OVERLAY_QUERY_SELECTOR` + `getOverlayKind`，再补 `overlay.scss` 兜底。

4. **模态打开时收起下层 tippy/下拉**  
   - Dialog / 全屏选择器打开前：对同锚点 tippy 调用 hide / `notifyAnchorLost`。  
   - 不要在打开 dialog 后立刻 `focus` 检索输入框（会再次唤起 tippy，造成叠层）。

5. **Vendor 写死 z-index 的处理顺序**  
   1. 能传 prop / 配置 → 不传固定值，交给 manager。  
   2. 不能改 vendor → 纳入 `z-index-manager` watcher（识别默认 `2000`/`1000` 并按 DIALOG 重分配）。  
   3. 同步在 `overlay.scss` 用 `var(--bklog-el-z, var(--bklog-z-dialog))`（必要时 `!important`）兜住 mask + wrapper。  
   4. 禁止只在业务 SCSS 写死一个更大的静态数字“盖过去”。

6. **Tippy 浅色主题弹层特异性与内容背景兜底（防黑底回归）**  
   - 宿主（如 Monitor / Vue2 主站）或旧版依赖（`@blueking/log-web` 等）存在特异性为 `(0, 2, 0)` 的 `[data-tippy-root] .tippy-box { background-color: #333; color: #fff; }`；若业务仅写 `.tippy-box[data-theme~='xxx']`（同样为 `(0, 2, 0)`），在样式加载顺序变化时会被盖回 `#333` 黑底，同时 `(0, 3, 0)` 的 `.tippy-arrow` / `.tippy-content` 仍生效，表现为“白箭头 + 暗黑底 + 暗色文字不可读”。
   - **强制写法**：自定义 Tippy 主题一律加 `[data-tippy-root]` 前缀抬升至 `(0, 3, 0)`（如 `[data-tippy-root] .tippy-box[data-theme~='xxx']`），且**弹层根内容容器本身必须声明 `background-color: var(--bklog-surface, var(--td-bg-color-container))`**，不得假设外层 `.tippy-box` 背景永远有效。

### Step 3 · Overlay Registry Contracts（必须满足）

来源：`OVERLAY_RULES`（`overlay-registry.js`）

| ID | 规则 |
| --- | --- |
| R1 | open 前 `register(id, { type, group, parentId, anchor })` |
| R2 | 关外层先关 children；同 `group` 互斥 |
| R3 | 锚点丢失 / 尺寸变 0 / 输入被替换成 tag：先 hide 再改 DOM |
| R4 | click-outside 用 `closest(rootSelector\|ignoreSelector)` |
| R5 | Dialog visible 双向回写 |
| R6 | `appendTo: body` + `strategy: 'fixed'`；无效矩形不准交给 popper |
| R7 | z-index 只从 manager / Registry 取 |
| R8 | `onUnmounted` 必须 `dispose`，不能只 hide |

### Step 4 · Verify Before Delivery

打开顺序自检（浏览器 DevTools）：

1. 先开 tippy/下拉，再开 dialog：dialog 的计算 `z-index` **必须大于** tippy。  
2. Message/Notification 始终高于当前 dialog。  
3. 关闭 dialog 后 tippy 不应残留在 dialog 之上的“幽灵层”。  
4. 嵌套：子弹层 `z-index` > 父弹层。

快速探针（可在控制台执行，勿写入仓库）：

```js
getComputedStyle(document.querySelector('[data-tippy-root]')).zIndex
getComputedStyle(document.querySelector('.bk-dialog-wrapper, .t-dialog__ctx')).zIndex
```

---

## Decision Table

| 场景 | 正确做法 | 错误做法 |
| --- | --- | --- |
| 新 Tippy 建议/菜单 | `createOverlayTippy`，不传 `zIndex` | `tippy(..., { zIndex: 9999 })` |
| TDesign Dialog/Drawer | 依赖 watcher + `overlay.scss`；或 `useOverlayZIndex` | `:z-index="5000"` 写死 |
| 第三方 IP 选择器等 | watcher 识别 + theme 兜底 `--bklog-el-z` | 业务里 `z-index: 10000 !important` |
| 打开模态前已有 Option 面板 | 先 hide tippy，再开 dialog | 只 `reposition` tippy 并 focus 输入框 |
| 页面内局部叠层（表头吸顶） | `--bklog-z-sticky` 等布局层 | 用 `9999` 冒充浮层 |
| Tippy 浅色业务弹层样式 | `[data-tippy-root] .tippy-box[data-theme~='xxx']` + 内容根设 `--bklog-surface` | 仅写 `.tippy-box[data-theme~='xxx']` 且内容根背景透明 |

---

## Anti-Patterns（复发清单）

1. 业务 SCSS/内联写死 `z-index ≥ 2000` 的魔法数。  
2. tippy 默认 `9999` 未走 adapter，压过 dialog 地板 `3000`。  
3. Vendor dialog `style.zIndex = 2000` 被当成“显式合法值”而跳过重分配。  
4. 只抬 wrapper、不抬 mask/父级，导致遮罩仍低于 tippy。  
5. 打开 dialog 后 focus 原输入框 → tippy 再次 show → 视觉重合。
6. 自定义 Tippy 浅色主题仅用 `.tippy-box[data-theme~='...']` `(0,2,0)` 且内容容器无背景色，被宿主/依赖的 `[data-tippy-root] .tippy-box` 盖成 `#333` 黑底。

---

## Minimal Code Patterns

```ts
// 仅层号
import { useOverlayZIndex } from '@/shared/global/overlay';
const zIndex = useOverlayZIndex(() => visible.value, 'DIALOG');
```

```ts
// Tippy
import { createOverlayTippy } from '@/shared/global/overlay';
const tippy = createOverlayTippy({
  id: 'retrieve-search-suggest',
  group: 'retrieve-search-suggest',
  tippy: { refContent, tippyOptions /* 不要写 zIndex */ },
});
```

```scss
// 新浮层根节点兜底（配合 watcher 写 --bklog-el-z）
.my-vendor-dialog-root {
  z-index: var(--bklog-el-z, var(--bklog-z-dialog));
}

// Tippy 浅色业务弹层：抬高到 (0,3,0) + 内容根自带背景兜底
[data-tippy-root] .tippy-box[data-theme~='my-light-popover'] {
  color: var(--bklog-text-primary, var(--td-text-color-primary));
  background-color: var(--bklog-surface, var(--td-bg-color-container));
  border: var(--bklog-border-width) solid var(--bklog-border-muted, var(--td-component-stroke));
  box-shadow: var(--bklog-shadow-popup, var(--td-shadow-2));

  .tippy-arrow {
    color: var(--bklog-surface, var(--td-bg-color-container));
  }

  .tippy-content {
    padding: 0 !important;
  }
}

.my-light-popover-content {
  background-color: var(--bklog-surface, var(--td-bg-color-container));
}
```
