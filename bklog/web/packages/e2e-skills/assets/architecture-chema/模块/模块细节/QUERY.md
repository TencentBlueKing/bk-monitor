# QUERY：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含10个细项、20条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["输入或历史"]
  N1["编译字段与操作符"]
  N2["组装keyword和addition"]
  N3["检索请求"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-QUERY-D-001 · UI与语句请求互斥

UI请求addition+keyword=*；语句请求keyword+空addition。

- 类型：atomic；上级总览：LOG-QUERY-003；优先级：P0。
- 具体分支：`const searchParams =`。
- 源码：[src/store/services/retrieve-query.service.js:120](../../../src/store/services/retrieve-query.service.js#L120)。
- 用例：[TC-QUERY-D-001-01](../../测试用例/模块细节/QUERY.md#tc-query-d-001-01)、[TC-QUERY-D-001-02](../../测试用例/模块细节/QUERY.md#tc-query-d-001-02)。

## LOG-QUERY-D-002 · 布尔与分词操作符请求转换

布尔操作与不区分大小写text有单独转换，移除IP伪字段。

- 类型：atomic；上级总览：LOG-QUERY-002；优先级：P0。
- 具体分支：`buildOriginAddition`。
- 源码：[src/store/services/retrieve-query.service.js:70](../../../src/store/services/retrieve-query.service.js#L70)。
- 用例：[TC-QUERY-D-002-01](../../测试用例/模块细节/QUERY.md#tc-query-d-002-01)、[TC-QUERY-D-002-02](../../测试用例/模块细节/QUERY.md#tc-query-d-002-02)。

## LOG-QUERY-D-003 · 引用与保护文本编译

正常模式屏蔽受保护片段，light模式跳过重复抽取。

- 类型：atomic；上级总览：LOG-QUERY-003；优先级：P0。
- 具体分支：`shieldProtectedSpans(normalizedText)`。
- 源码：[src/hooks/log-query-compiler/compiler.ts:66](../../../src/hooks/log-query-compiler/compiler.ts#L66)。
- 用例：[TC-QUERY-D-003-01](../../测试用例/模块细节/QUERY.md#tc-query-d-003-01)、[TC-QUERY-D-003-02](../../测试用例/模块细节/QUERY.md#tc-query-d-003-02)。

## LOG-QUERY-D-004 · 空输入与编译输出模式

空输入返回空AST/tokens；query-string/ui-condition使用统一编译链。

- 类型：atomic；上级总览：LOG-QUERY-003；优先级：P1。
- 具体分支：`if (!normalizedText)`。
- 源码：[src/hooks/log-query-compiler/compiler.ts:55](../../../src/hooks/log-query-compiler/compiler.ts#L55)。
- 用例：[TC-QUERY-D-004-01](../../测试用例/模块细节/QUERY.md#tc-query-d-004-01)、[TC-QUERY-D-004-02](../../测试用例/模块细节/QUERY.md#tc-query-d-004-02)。

## LOG-QUERY-D-005 · 新检索页操作与选区清理

new-search-page-is不应误当当前页排除操作。

- 类型：atomic；上级总览：LOG-QUERY-002；优先级：P1。
- 具体分支：`isNewSearchPage`。
- 源码：[src/store/actions/query-condition-actions.js:23](../../../src/store/actions/query-condition-actions.js#L23)。
- 用例：[TC-QUERY-D-005-01](../../测试用例/模块细节/QUERY.md#tc-query-d-005-01)、[TC-QUERY-D-005-02](../../测试用例/模块细节/QUERY.md#tc-query-d-005-02)。

## LOG-QUERY-D-006 · AI解析条件与手动编辑

解析后的筛选列表可编辑，独立于普通输入模式。

- 类型：atomic；上级总览：LOG-QUERY-003；优先级：P0。
- 具体分支：`handleFilterChange`。
- 源码：[src/views/retrieve-v3/search-bar/index.tsx:442](../../../src/views/retrieve-v3/search-bar/index.tsx#L442)。
- 用例：[TC-QUERY-D-006-01](../../测试用例/模块细节/QUERY.md#tc-query-d-006-01)、[TC-QUERY-D-006-02](../../测试用例/模块细节/QUERY.md#tc-query-d-006-02)。

## LOG-QUERY-D-007 · URL相对时间与绝对时间恢复

时间及场景参数经统一URL解析器序列化。

- 类型：atomic；上级总览：LOG-QUERY-004；优先级：P0。
- 具体分支：`resolveParamsToUrl()`。
- 源码：[src/store/url-resolver.ts:475](../../../src/store/url-resolver.ts#L475)。
- 用例：[TC-QUERY-D-007-01](../../测试用例/模块细节/QUERY.md#tc-query-d-007-01)、[TC-QUERY-D-007-02](../../测试用例/模块细节/QUERY.md#tc-query-d-007-02)。

## LOG-QUERY-D-008 · 显示别名与原始字段集合

展示别名过滤虚拟/重复别名；原始字段集合另行读取。

- 类型：atomic；上级总览：LOG-QUERY-001；优先级：P0。
- 具体分支：`resolveFilteredFieldList`。
- 源码：[src/store/services/retrieve-query.service.js:28](../../../src/store/services/retrieve-query.service.js#L28)。
- 用例：[TC-QUERY-D-008-01](../../测试用例/模块细节/QUERY.md#tc-query-d-008-01)、[TC-QUERY-D-008-02](../../测试用例/模块细节/QUERY.md#tc-query-d-008-02)。

## LOG-QUERY-D-009 · 主机/拓扑/模板/动态分组选择与清空

找到非空节点类型后合并value；空选择有独立分支。

- 类型：atomic；上级总览：LOG-QUERY-005；优先级：P0。
- 具体分支：`const handleIpSelectorValueChange`。
- 源码：[src/views/retrieve-v2/search-bar/components/ip-selector.vue:78](../../../src/views/retrieve-v2/search-bar/components/ip-selector.vue#L78)。
- 用例：[TC-QUERY-D-009-01](../../测试用例/模块细节/QUERY.md#tc-query-d-009-01)、[TC-QUERY-D-009-02](../../测试用例/模块细节/QUERY.md#tc-query-d-009-02)。

## LOG-QUERY-D-010 · 历史恢复字段与场景接口分流

恢复keyword/addition/ip_chooser/search_mode及场景条件，非全量页面快照。

- 类型：atomic；上级总览：LOG-QUERY-006；优先级：P0。
- 具体分支：`handleClickHistory(item)`。
- 源码：[src/views/retrieve-v2/sub-bar/query-history.vue:32](../../../src/views/retrieve-v2/sub-bar/query-history.vue#L32)。
- 用例：[TC-QUERY-D-010-01](../../测试用例/模块细节/QUERY.md#tc-query-d-010-01)、[TC-QUERY-D-010-02](../../测试用例/模块细节/QUERY.md#tc-query-d-010-02)。

## LOG-QUERY-D-011 · 刷新周期相对时间与定时重查

周期切换重建定时器；handleRefresh 推进相对时间并 fire AUTO_REFRESH。

- 类型：atomic；上级总览：LOG-QUERY-007；优先级：P0。
- 具体分支：`createRefreshTimerTask`。
- 源码：[src/views/retrieve-v2/sub-bar/auto-refresh-new.tsx:103](../../../../src/views/retrieve-v2/sub-bar/auto-refresh-new.tsx#L103)。
- 用例：[TC-QUERY-D-011-01](../../测试用例/模块细节/QUERY.md#tc-query-d-011-01)、[TC-QUERY-D-011-02](../../测试用例/模块细节/QUERY.md#tc-query-d-011-02)。

## LOG-QUERY-D-012 · 索引切换默认条件与旧条件清理

无 URL 索引时优先有权限且非无数据标签；切换可套用索引默认 query/addition 并清旧结果。

- 类型：atomic；上级总览：LOG-QUERY-001；优先级：P0。
- 具体分支：`handleIndexSetSelected`。
- 源码：[src/views/retrieve-v2/sub-bar/index.vue:171](../../../../src/views/retrieve-v2/sub-bar/index.vue#L171)。
- 用例：[TC-QUERY-D-012-01](../../测试用例/模块细节/QUERY.md#tc-query-d-012-01)、[TC-QUERY-D-012-02](../../测试用例/模块细节/QUERY.md#tc-query-d-012-02)。

## LOG-QUERY-D-013 · 检索语句联想键盘与语法帮助

字段/运算符/值联想；上下键加回车选择；语法帮助打开 query_string 文档。

- 类型：atomic；上级总览：LOG-QUERY-003；优先级：P1。
- 具体分支：`handleKeydown`。
- 源码：[src/views/retrieve-v2/search-bar/sql-mode/sql-query-options.vue:480](../../../../src/views/retrieve-v2/search-bar/sql-mode/sql-query-options.vue#L480)。
- 用例：[TC-QUERY-D-013-01](../../测试用例/模块细节/QUERY.md#tc-query-d-013-01)、[TC-QUERY-D-013-02](../../测试用例/模块细节/QUERY.md#tc-query-d-013-02)。

## LOG-QUERY-D-014 · 索引集多条件搜索标签过滤与组合收藏

按 name/id/业务/采集/结果表搜索；可隐藏无数据标签；联合组合可收藏。

- 类型：atomic；上级总览：LOG-QUERY-001；优先级：P1。
- 具体分支：`matchSearchKeyword`。
- 源码：[src/views/retrieve-v2/components/index-set-choice/index-set-list.tsx:107](../../../../src/views/retrieve-v2/components/index-set-choice/index-set-list.tsx#L107)。
- 用例：[TC-QUERY-D-014-01](../../测试用例/模块细节/QUERY.md#tc-query-d-014-01)、[TC-QUERY-D-014-02](../../测试用例/模块细节/QUERY.md#tc-query-d-014-02)。

## LOG-QUERY-D-015 · 查询历史搜索与创建收藏

本地过滤 query_string；每条历史可 BookmarkPop 建收藏。

- 类型：atomic；上级总览：LOG-QUERY-006；优先级：P1。
- 具体分支：`filterHistoryRecords`。
- 源码：[src/views/retrieve-v2/sub-bar/query-history.vue:29](../../../../src/views/retrieve-v2/sub-bar/query-history.vue#L29)。
- 用例：[TC-QUERY-D-015-01](../../测试用例/模块细节/QUERY.md#tc-query-d-015-01)、[TC-QUERY-D-015-02](../../测试用例/模块细节/QUERY.md#tc-query-d-015-02)。

## LOG-QUERY-D-016 · 时间时区变化后刷新字段

时间变更始终重拉字段再查询；时区在场景空筛选时 skip。

- 类型：atomic；上级总览：LOG-QUERY-004；优先级：P1。
- 具体分支：`handleTimeRangeChange`。
- 源码：[src/views/retrieve-v2/sub-bar/time-setting.vue:65](../../../../src/views/retrieve-v2/sub-bar/time-setting.vue#L65)。
- 用例：[TC-QUERY-D-016-01](../../测试用例/模块细节/QUERY.md#tc-query-d-016-01)、[TC-QUERY-D-016-02](../../测试用例/模块细节/QUERY.md#tc-query-d-016-02)。

## LOG-QUERY-D-017 · 更多菜单采集详情显示与跳转

外部/场景/联合隐藏更多；V2 管理跳 manage-collection 带 collectorId/typeKey。

- 类型：atomic；上级总览：LOG-QUERY-008；优先级：P1。
- 具体分支：`setShowLiList`。
- 源码：[src/views/retrieve-v2/sub-bar/more-setting.vue:119](../../../../src/views/retrieve-v2/sub-bar/more-setting.vue#L119)。
- 用例：[TC-QUERY-D-017-01](../../测试用例/模块细节/QUERY.md#tc-query-d-017-01)、[TC-QUERY-D-017-02](../../测试用例/模块细节/QUERY.md#tc-query-d-017-02)。

## LOG-QUERY-D-018 · 临时分享时间有效期与失败反馈

静态写时间戳，动态保留相对串；有效期<=90 天；成功复制 /#/share/token。

- 类型：atomic；上级总览：LOG-QUERY-006；优先级：P1。
- 具体分支：`handleShareLinkClick`。
- 源码：[src/views/retrieve-v2/sub-bar/share-link.tsx:116](../../../../src/views/retrieve-v2/sub-bar/share-link.tsx#L116)。
- 用例：[TC-QUERY-D-018-01](../../测试用例/模块细节/QUERY.md#tc-query-d-018-01)、[TC-QUERY-D-018-02](../../测试用例/模块细节/QUERY.md#tc-query-d-018-02)。

## LOG-QUERY-D-019 · 旧版加载导出与切回新版

initIframe 加载旧包；validateResources 失败展示错误；导出走父页；切回写 v3。

- 类型：atomic；上级总览：LOG-QUERY-009；优先级：P1。
- 具体分支：`initIframe`。
- 源码：[src/views/retrieve/container.tsx:108](../../../../src/views/retrieve/container.tsx#L108)。
- 用例：[TC-QUERY-D-019-01](../../测试用例/模块细节/QUERY.md#tc-query-d-019-01)、[TC-QUERY-D-019-02](../../测试用例/模块细节/QUERY.md#tc-query-d-019-02)。
