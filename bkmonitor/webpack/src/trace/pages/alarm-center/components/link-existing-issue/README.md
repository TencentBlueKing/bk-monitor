# LinkExistingIssue（选择 Issues 模块）

告警跟进弹窗「关联已有 Issue」使用的可复用选择模块：远程搜索 Issue 列表、已关联项置灰、选中后展示 Issue 原配置与关联提示。

- 组件：`link-existing-issue.tsx`
- 样式：`link-existing-issue.scss`
- 图标：直接使用 iconfont 自带样式 `icon-monitor icon-mc-user-group`（`\ue607`），不额外加圆底或改色

## 1. 对外接口

### Props

| 属性 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `modelValue` | `string` | `''` | 选中的 Issue ID（单选，受控） |
| `bizId` | `number \| string` | `''` | 业务 ID，用于列表查询范围 |
| `relatedIssueIds` | `string[]` | `[]` | 已关联的 Issue ID，命中项置灰不可选并显示「· 已关联」 |
| `disabled` | `boolean` | `false` | 禁用选择器 |

### Emits

| 事件 | 载荷 | 说明 |
|---|---|---|
| `update:modelValue` | `string` | 选中项变化（清空时为 `''`） |
| `change` | `LinkExistingIssueItem \| null` | 回传完整对象，提交时用于组装 `{ bk_biz_id, alert_id, issue_id }` |

### 暴露方法

- `validate(): boolean` — 未选择时写入错误提示「请选择 Issue」并返回 `false`，供弹窗控制「确认关联」按钮与提交前校验。

### 导出类型

```ts
import LinkExistingIssue, { type LinkExistingIssueItem, type LinkExistingIssueRemindReceiver } from '.../link-existing-issue';
```

- `LinkExistingIssueItem`：`IssueItem` + `expected_resolve_time` / `is_overdue` / `remind_receivers`
- `LinkExistingIssueRemindReceiver`：`{ type: 'user' | 'group'; id: string | number; display_name?: string }`

### 最小接入示例

```tsx
const selectedId = shallowRef('');
const selectedIssue = shallowRef<LinkExistingIssueItem | null>(null);
const selectRef = shallowRef<{ validate: () => boolean } | null>(null);

<LinkExistingIssue
  ref={el => (selectRef.value = el)}
  modelValue={selectedId.value}
  bizId={bizId}
  relatedIssueIds={relatedIssueIds}
  onUpdate:modelValue={(v: string) => (selectedId.value = v)}
  onChange={(v: LinkExistingIssueItem | null) => (selectedIssue.value = v)}
/>;

// 提交前
if (!selectRef.value?.validate()) return;
```

## 2. 数据依赖

| 用途 | 接口 | 说明 |
|---|---|---|
| 候选列表 | `POST fta/issue/issue/search/`（`monitor-api/modules/issue.js` → `issueSearch`） | `bk_biz_ids: [bizId]`、`conditions`、`page`、`page_size: 20`、`show_aggs/show_dsl/show_trend: false` |
| 关键词搜索 | 同上 | `conditions: [{ key: 'name', method: 'include', value: [keyword] }]`（后端映射到 `name.raw`，大小写不敏感包含） |
| 提醒人名称兜底 | `GET rest/v2/notice_group/get_receiver/`（`getReceiver`） | 用户组名称；展开下拉时拉一次并缓存 |
| 已关联 Issue | `GET fta/issue/issue/alert_issues/`（`alertIssues`） | **由弹窗调用**，把结果 ID 传给 `relatedIssueIds` |

组件内不请求 `alert_issues`，避免与弹窗顶部「已关联 Issue」提示条重复请求。

## 3. 行为约定

- 下拉展开时首拉列表；搜索防抖 300ms，仅在展开态请求；滚动到底加载下一页（`hasMore = 已加载条数 < total`）。
- 用 `requestId` 丢弃过期响应；`onScopeDispose` 清理请求序号与防抖。
- **读失败不静默**：请求失败时 `noDataText` 显示「加载失败」，不渲染成「无数据」。
- `bizId` 变化时重置列表、选中项与分页。
- 选中项从已加载映射表回显；`change` 回传完整对象。
- 提示文案按状态切换：`resolved` / `archived` →「关联后不会重新打开此 Issue。」；其余 →「仅关联告警，保留 Issue 原有配置。」。
- 预期解决时间行：`is_overdue === true` 且状态不是 `resolved` / `archived` 时，在时间后展示「已超时」标记（PRD FR-4 / FR-5）。

## 4. 设计稿对齐

| 节点 | 规格 |
|---|---|
| `445-5443` 选择框 | border `1px #c1cde5`、圆角 4px、高 32px、左右内边距 8px、占位 `#979ba5` |
| `445-5398` 下拉面板 | 圆角 4px、无阴影、选项 hover `#f0f4fa`、已关联项 `#c4c6cc` 且 hover 不变色 |
| `642-11571` / `642-11643` Issue 原配置 | 背景 `#f5f7fa`、边框 `1px #dcdee5`、圆角 2px；内边距 `16px 24px 20px`；label 列宽 126px（`642-11576` 状态 x=48、`445-5446` 未解决 x=174）；label/value 14px、行高 17px；四项之间间距固定 14px；人员标签高 24px 不撑开行距 |
| `445-5434` 人员标签 | 背景 `#f0f4fa`、圆角 4px、高 24px、内边距 `0 8px 0 4px`、图标 20×20 |

## 5. i18n

已新增（`src/monitor-pc/lang/`）：

- `button.ts`：`跟进处理`
- `form-label.ts`：`选择 Issue`、`预期解决时间`、`超时通知提醒人`
- `tips.ts`：`请选择 Issue`、`仅关联告警，保留 Issue 原有配置。`、`关联后不会重新打开此 Issue。`、`已超时`

复用既有词条：`已关联`、`状态`、`负责人`、`未设置`、`未指派`、`无数据`、`加载中...`、`加载失败`。

> 注意：`mergeI18nJson()` 对重复 key 会加前缀并报错，新增前先确认 key 未存在；带空格的 key 必须加引号。

## 6. 样式注意

- 选择框/下拉面板基于 bkui-vue `Select` 默认结构覆盖（`.bk-select-trigger .bk-select-tag` / `.bk-input`、`.bk-popover.bk-pop2-content.bk-select-popover.link-existing-issue-popover`）。
- 同一目标选择器的多条规则必须按 **优先级从低到高** 排列，否则触发 stylelint `no-descending-specificity`。
- 属性顺序遵循 `stylelint-config-recess-order`（如 `min-width` 在 `height` 前、`gap` 在 `align-items` 前）。

## 7. 规范与约束

- **ID 一律字符串**（告警 ID、Issue ID 禁止转 `Number`）；时间戳统一 Unix 秒，`null` 表示未设置。
- 权限：只读 `VIEW_EVENT`（`search` / `alert_issues`），写 `MANAGE_EVENT`（`link_alert` / `create_from_alert` / `update_deadline`）。
- 仓库数据保护：禁止把任何 Mock / 线上 / 真实业务数据写入代码、测试夹具或文档；示例一律使用占位值。
- 新增或修改 `define/global_config.py` 的注册项时需跑全量注册契约单测（与本组件无关，仅提醒）。

## 8. 后续接入清单（正式「告警跟进」弹窗）

1. **弹窗容器**：宽 804、标题「告警跟进」、`header-position='left'`、底部「确认关联 / 取消」。
2. **顶部已关联提示条**：调 `alertIssues({ bk_biz_id, alert_id })`
   - `alert_found=false` → 提示「无法定位该告警」并禁止提交；
   - `read_partial=true` + `partial_errors` → 提示关系信息不完整，但允许继续跟进；
   - 子 Issue 被合并时按 `redirected_from` 去重展示主 Issue。
3. **跟进方式**：radio「新建 Issue / 关联已有 Issue」；新建走 `POST fta/issue/issue/create_from_alert/`（`client_request_id` 幂等、可选快捷屏蔽 `shield`）。
4. **提交**：`POST fta/issue/issue/link_alert/`（`bk_biz_id` / `alert_id` / `issue_id`）
   - 允许任意状态，不重开、不改负责人/期限/提醒、不建屏蔽；
   - 重复关联幂等（`already_linked=true`）；
   - 目标为已合并子 Issue 时返回 `IssueFrozenError(3337109)`，需引导关联主 Issue。
5. **需补词条**（接入时添加）：`告警跟进`、`跟进方式`、`新建 Issue`、`关联已有 Issue`、`确认关联`、`已关联 Issue`、`无法定位该告警`、`关联关系信息不完整，可继续跟进`。
6. **企微入口**：`autoShowAlertAction=followup` 打开告警详情并自动弹窗；汇总通知（`collect_count > 1`）需用户先选择告警，禁止默认选中第一条。
7. **入口与告警状态**：告警详情「跟进处理」入口不校验告警状态（已确认 / 已屏蔽 / 已恢复 / 已关闭均可跟进，PRD FR-1）；无法定位告警时禁止提交，不得改用其他告警。

## 9. 已知限制 / 待确认

- **后端未就绪**：`expected_resolve_time`、`remind_receivers`、`alert_issues` 依赖后端 PR #13971（当前仓库无相关实现）。未部署时详情卡片显示「未设置」、已关联提示条读取失败。
- 提醒人名称：接口仅给 `{ type, id }` 时，用户组走 `getReceiver()` 兜底、用户直接显示 `id`；建议后端补 `display_name`。
- 未做：合并子 Issue 置灰/提示（`merge_status`）、`followup_api_version` 判版、选中后调 `issueDetail` 兜底（detail 返回层级为 `reminder.remind_receivers`）。
- 「已超时」依赖后端 `is_overdue` 字段；字段缺失时不展示标记。
- 设计稿中「超时通知提醒人」为纯文本，当前实现为标签形态，待确认。
- 人员标签图标统一使用 iconfont 群组图标 `icon-mc-user-group`，未按 `type` 区分单用户。
