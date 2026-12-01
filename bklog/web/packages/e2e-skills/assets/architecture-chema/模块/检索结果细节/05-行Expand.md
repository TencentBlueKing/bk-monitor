# 检索结果细节：行Expand

[返回细节索引](../../验证方案/检索结果自测.md)

本页将用户可见动作关联到具体实现分支。预期为待执行的回归契约；风险项不表示当前实现已满足。

## LOG-RESULT-D-05-01 · 行Expand命中区与交互隔离

- 状态/分支：`ensureTableRowConfig / mouseup`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:1118](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L1118)；[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:1154](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L1154)。
- 用例：[TC-RESULT-D-05-01-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-01-o)、[TC-RESULT-D-05-01-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-01-t)。

## LOG-RESULT-D-05-02 · KV与JSON切换及默认层级

- 状态/分支：`activeExpandView / deep`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:140](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L140)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:91](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L91)。
- 用例：[TC-RESULT-D-05-02-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-02-o)、[TC-RESULT-D-05-02-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-02-t)。

## LOG-RESULT-D-05-03 · KV字段搜索提交与清空

- 状态/分支：`activeSearchKeyword`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:443](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L443)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:450](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L450)。
- 用例：[TC-RESULT-D-05-03-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-03-o)、[TC-RESULT-D-05-03-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-03-t)。

## LOG-RESULT-D-05-04 · 字段眼睛、别名与单字段复制

- 状态/分支：`handleCopyFieldValue / showFieldAlias`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/result-comp/kv-list.vue:84](../../../src/views/retrieve-v2/result-comp/kv-list.vue#L84)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:159](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L159)。
- 用例：[TC-RESULT-D-05-04-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-04-o)、[TC-RESULT-D-05-04-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-04-t)。

## LOG-RESULT-D-05-05 · Expand复制的缓存与降级路径

- 状态/分支：`getCopyRowsFromMemory / getCopyRows`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：故障注入与降级契约。
- 源码：[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:422](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L422)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:417](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L417)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:441](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L441)。
- 用例：[TC-RESULT-D-05-05-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-05-o)、[TC-RESULT-D-05-05-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-05-t)。

## LOG-RESULT-D-05-06 · 展开状态与虚拟行身份

- 状态/分支：`ensureTableRowConfig / rowKey`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:1118](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L1118)；[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:1180](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L1180)。
- 用例：[TC-RESULT-D-05-06-O](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-06-o)、[TC-RESULT-D-05-06-T](../../测试用例/检索结果细节/05-行Expand.md#tc-result-d-05-06-t)。
