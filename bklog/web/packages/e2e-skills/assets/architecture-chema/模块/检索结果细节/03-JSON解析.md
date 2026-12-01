# 检索结果细节：JSON解析

[返回细节索引](../../验证方案/检索结果自测.md)

本页将用户可见动作关联到具体实现分支。预期为待执行的回归契约；风险项不表示当前实现已满足。

## LOG-RESULT-D-03-01 · 关闭与开启解析：对象、数组、字符串

- 状态/分支：`TABLE_JSON_FORMAT=_1`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/global/json-formatter.vue:703](../../../src/global/json-formatter.vue#L703)；[src/global/json-formatter.vue:664](../../../src/global/json-formatter.vue#L664)；[src/global/json-formatter.vue:45](../../../src/global/json-formatter.vue#L45)。
- 用例：[TC-RESULT-D-03-01-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-01-o)、[TC-RESULT-D-03-01-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-01-t)。

## LOG-RESULT-D-03-02 · JSON深度默认值与合法边界

- 状态/分支：`TABLE_JSON_FORMAT_DEPTH=_2`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/components/result-storage/index.tsx:142](../../../src/views/retrieve-v2/components/result-storage/index.tsx#L142)；[src/views/retrieve-v2/components/result-storage/index.tsx:328](../../../src/views/retrieve-v2/components/result-storage/index.tsx#L328)；[src/store/default-values.ts:403](../../../src/store/default-values.ts#L403)。
- 用例：[TC-RESULT-D-03-02-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-02-o)、[TC-RESULT-D-03-02-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-02-t)。

## LOG-RESULT-D-03-03 · JSON深度越界及异常输入

- 状态/分支：`Number(val) 后1..15钳制`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：输入边界；小数/NaN待产品验证。
- 源码：[src/views/retrieve-v2/components/result-storage/index.tsx:144](../../../src/views/retrieve-v2/components/result-storage/index.tsx#L144)。
- 用例：[TC-RESULT-D-03-03-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-03-o)、[TC-RESULT-D-03-03-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-03-t)。

## LOG-RESULT-D-03-04 · 树节点独立展开折叠

- 状态/分支：`useJsonRoot / setExpand`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/hooks/use-json-root.ts:203](../../../src/hooks/use-json-root.ts#L203)；[src/hooks/use-json-formatter.ts:1299](../../../src/hooks/use-json-formatter.ts#L1299)。
- 用例：[TC-RESULT-D-03-04-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-04-o)、[TC-RESULT-D-03-04-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-04-t)。

## LOG-RESULT-D-03-05 · 非法与被截断JSON退回原文

- 状态/分支：`parseMarkedJson / jsonParseCache`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：异常契约。
- 源码：[src/global/json-formatter.vue:675](../../../src/global/json-formatter.vue#L675)；[src/global/json-formatter.vue:158](../../../src/global/json-formatter.vue#L158)。
- 用例：[TC-RESULT-D-03-05-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-05-o)、[TC-RESULT-D-03-05-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-05-t)。

## LOG-RESULT-D-03-06 · JSON大整数、0与false

- 状态/分支：`JSONBig useNativeBigInt`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：数据精度契约。
- 源码：[src/global/json-formatter.vue:146](../../../src/global/json-formatter.vue#L146)；[src/views/retrieve-core/marked-json.ts:258](../../../src/views/retrieve-core/marked-json.ts#L258)。
- 用例：[TC-RESULT-D-03-06-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-06-o)、[TC-RESULT-D-03-06-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-06-t)。

## LOG-RESULT-D-03-07 · 高亮跨JSON结构及原始字面量

- 状态/分支：`primitiveMarks / parseMarkedJson`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/global/json-formatter.vue:808](../../../src/global/json-formatter.vue#L808)；[src/views/retrieve-core/marked-json.ts:258](../../../src/views/retrieve-core/marked-json.ts#L258)。
- 用例：[TC-RESULT-D-03-07-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-07-o)、[TC-RESULT-D-03-07-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-07-t)。

## LOG-RESULT-D-03-08 · JSON叶子1000/16K边界与字段归属

- 状态/分支：`enableLeafTruncate / btn-json-leaf-more`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/global/json-formatter.vue:805](../../../src/global/json-formatter.vue#L805)；[src/hooks/use-json-formatter.ts:1234](../../../src/hooks/use-json-formatter.ts#L1234)；[src/storage/utils/retrieve-render-meta.ts:55](../../../src/storage/utils/retrieve-render-meta.ts#L55)。
- 用例：[TC-RESULT-D-03-08-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-08-o)、[TC-RESULT-D-03-08-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-08-t)。

## LOG-RESULT-D-03-09 · 对象父字段、flattened与点路径

- 状态/分支：`shouldHideExpandableObjectParent`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:280](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L280)；[src/views/retrieve-v2/components/result-cell-element/expand-view.vue:358](../../../src/views/retrieve-v2/components/result-cell-element/expand-view.vue#L358)；[src/views/retrieve-v2/result-comp/kv-list.vue:303](../../../src/views/retrieve-v2/result-comp/kv-list.vue#L303)。
- 用例：[TC-RESULT-D-03-09-O](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-09-o)、[TC-RESULT-D-03-09-T](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-09-t)。

## LOG-RESULT-D-03-10 · JSON 大对象分批渲染与降级

- 状态/分支：`scheduleRender`。
- 适用范围：检索结果主流程；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/global/json-view/index.ts:155](../../../../src/global/json-view/index.ts#L155)。
- 用例：[TC-RESULT-D-03-10-01](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-10-01)、[TC-RESULT-D-03-10-02](../../测试用例/检索结果细节/03-JSON解析.md#tc-result-d-03-10-02)。
