# 检索结果细节：时间与DateNano

[返回细节索引](../../验证方案/检索结果自测.md)

本页将用户可见动作关联到具体实现分支。预期为待执行的回归契约；风险项不表示当前实现已满足。

## LOG-RESULT-D-04-01 · 格式化开关保留原始值

- 状态/分支：`isFormatDate / date / date_nanos`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-core/base.ts:144](../../../src/views/retrieve-core/base.ts#L144)；[src/global/json-formatter.vue:401](../../../src/global/json-formatter.vue#L401)；[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:621](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L621)。
- 用例：[TC-RESULT-D-04-01-O](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-01-o)、[TC-RESULT-D-04-01-T](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-01-t)。

## LOG-RESULT-D-04-02 · DateNano小数精度边界

- 状态/分支：`date_nanos / decimalPart`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：精度契约；视图尾零策略待核对。
- 源码：[src/views/retrieve-core/base.ts:153](../../../src/views/retrieve-core/base.ts#L153)；[src/common/util.js:496](../../../src/common/util.js#L496)。
- 用例：[TC-RESULT-D-04-02-O](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-02-o)、[TC-RESULT-D-04-02-T](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-02-t)。

## LOG-RESULT-D-04-03 · 时区与带偏移量的纳秒值

- 状态/分支：`indexItem.timezone / window.timezone`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：风险契约：偏移量取数与时区入口差异。
- 源码：[src/views/retrieve-core/base.ts:144](../../../src/views/retrieve-core/base.ts#L144)；[src/common/util.js:496](../../../src/common/util.js#L496)。
- 用例：[TC-RESULT-D-04-03-O](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-03-o)、[TC-RESULT-D-04-03-T](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-03-t)。

## LOG-RESULT-D-04-04 · 数字时间与非法值隔离

- 状态/分支：`normalizeTimestampToMs`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：前端容错；非法date不能直接写入ES日期映射。
- 源码：[src/views/retrieve-core/base.ts:179](../../../src/views/retrieve-core/base.ts#L179)；[src/common/util.js:496](../../../src/common/util.js#L496)。
- 用例：[TC-RESULT-D-04-04-O](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-04-o)、[TC-RESULT-D-04-04-T](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-04-t)。

## LOG-RESULT-D-04-05 · 时间高亮与格式化协同

- 状态/分支：`parseResultMarkedText / precomputedSegments`。
- 适用范围：仅适用于 original,table；见独立用例前置。
- 依据类型：源码分支回归。
- 源码：[src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx:639](../../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L639)；[src/global/json-formatter.vue:546](../../../src/global/json-formatter.vue#L546)；[src/views/retrieve-core/base.ts:144](../../../src/views/retrieve-core/base.ts#L144)。
- 用例：[TC-RESULT-D-04-05-O](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-05-o)、[TC-RESULT-D-04-05-T](../../测试用例/检索结果细节/04-时间与DateNano.md#tc-result-d-04-05-t)。
