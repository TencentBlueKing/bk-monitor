# RELATED：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、12条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["目标行和索引"]
  N1["时间定位与游标"]
  N2["上下文或实时请求"]
  N3["滚动及复制"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-RELATED-D-001 · 上下文时间定位的缺失值判定

undefined/null/None阻止请求，数值0不应被误拒绝。

- 类型：atomic；上级总览：LOG-RELATED-001；优先级：P0。
- 具体分支：`const dtEventTimeStamp = getDtEventTimeStamp()`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts:54](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts#L54)。
- 用例：[TC-RELATED-D-001-01](../../测试用例/模块细节/RELATED.md#tc-related-d-001-01)。

## LOG-RELATED-D-002 · zero_index零值与无法定位

zero_index=0有效，-1或缺失添加无法定位提示。

- 类型：atomic；上级总览：LOG-RELATED-001；优先级：P0。
- 具体分支：`const zeroIndex = res.data.zero_index`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts:80](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts#L80)。
- 用例：[TC-RELATED-D-002-01](../../测试用例/模块细节/RELATED.md#tc-related-d-002-01)、[TC-RELATED-D-002-02](../../测试用例/模块细节/RELATED.md#tc-related-d-002-02)。

## LOG-RELATED-D-003 · 上下文顶部补页保持视点

上翻插入后补偿滚动高度差。

- 类型：atomic；上级总览：LOG-RELATED-001；优先级：P0。
- 具体分支：`const beforeHeight = scrollHeight`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts:111](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts#L111)。
- 用例：[TC-RELATED-D-003-01](../../测试用例/模块细节/RELATED.md#tc-related-d-003-01)、[TC-RELATED-D-003-02](../../测试用例/模块细节/RELATED.md#tc-related-d-003-02)。

## LOG-RELATED-D-004 · 切目标及卸载的请求序号

迟到上下文响应通过序号隔离。

- 类型：atomic；上级总览：LOG-RELATED-004；优先级：P0。
- 具体分支：`if (currentSeq !== requestSeq)`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts:67](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts#L67)。
- 用例：[TC-RELATED-D-004-01](../../测试用例/模块细节/RELATED.md#tc-related-d-004-01)。

## LOG-RELATED-D-005 · 实时5秒轮询与暂停

开关先清旧timer，开启每5秒发请求。

- 类型：atomic；上级总览：LOG-RELATED-002；优先级：P0。
- 具体分支：`const togglePoll`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts:100](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts#L100)。
- 用例：[TC-RELATED-D-005-01](../../测试用例/模块细节/RELATED.md#tc-related-d-005-01)、[TC-RELATED-D-005-02](../../测试用例/模块细节/RELATED.md#tc-related-d-005-02)。

## LOG-RELATED-D-006 · 实时跟随底部与手动回看

只在处于底部时自动滚动追加内容。

- 类型：atomic；上级总览：LOG-RELATED-002；优先级：P1。
- 具体分支：`const handleScroll`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts:108](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts#L108)。
- 用例：[TC-RELATED-D-006-01](../../测试用例/模块细节/RELATED.md#tc-related-d-006-01)。

## LOG-RELATED-D-007 · 实时缓冲裁剪的前后边界

超过上限时按shiftLength同步裁剪显示与rawList。

- 类型：atomic；上级总览：LOG-RELATED-003；优先级：P1。
- 具体分支：`common.logList.value.length > maxLength`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts:66](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts#L66)。
- 用例：[TC-RELATED-D-007-01](../../测试用例/模块细节/RELATED.md#tc-related-d-007-01)。

## LOG-RELATED-D-008 · 实时复制顺序与选区恢复

复制reverseLogList+logList以换行连接，并恢复原选区。

- 类型：atomic；上级总览：LOG-RELATED-004；优先级：P1。
- 具体分支：`const handleCopy`。
- 源码：[src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts:114](../../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts#L114)。
- 用例：[TC-RELATED-D-008-01](../../测试用例/模块细节/RELATED.md#tc-related-d-008-01)、[TC-RELATED-D-008-02](../../测试用例/模块细节/RELATED.md#tc-related-d-008-02)。

## LOG-RELATED-D-009 · 包含不包含多词高亮与命中导航

包含/不包含多词；高亮最多 5 词并转义；HighlightControl 上下跳转。

- 类型：atomic；上级总览：LOG-RELATED-001；优先级：P1。
- 具体分支：`handleFilterType`。
- 源码：[src/views/retrieve-v3/search-result/original-log/components/data-filter/index.tsx:143](../../../../src/views/retrieve-v3/search-result/original-log/components/data-filter/index.tsx#L143)。
- 用例：[TC-RELATED-D-009-01](../../测试用例/模块细节/RELATED.md#tc-related-d-009-01)、[TC-RELATED-D-009-02](../../测试用例/模块细节/RELATED.md#tc-related-d-009-02)。
