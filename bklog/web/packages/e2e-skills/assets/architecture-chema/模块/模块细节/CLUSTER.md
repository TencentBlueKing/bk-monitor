# CLUSTER：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含11个细项、21条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["聚类状态"]
  N1["敏感度分组同比"]
  N2["模式请求"]
  N3["备注维度及模板"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-CLUSTER-D-001 · 开通状态轮询停止与重入

未完成状态轮询；切索引及生命周期清理旧轮询。

- 类型：atomic；上级总览：LOG-CLUSTER-001；优先级：P0。
- 具体分支：`const startPolling`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/index.tsx:132](../../../src/views/retrieve-v3/search-result/log-clustering/index.tsx#L132)。
- 用例：[TC-CLUSTER-D-001-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-001-01)、[TC-CLUSTER-D-001-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-001-02)。

## LOG-CLUSTER-D-002 · 敏感度列表排序与请求

敏感度层级按数值降序构造请求。

- 类型：atomic；上级总览：LOG-CLUSTER-003；优先级：P1。
- 具体分支：`clusterLevel.sort`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/index.tsx:193](../../../src/views/retrieve-v3/search-result/log-clustering/index.tsx#L193)。
- 用例：[TC-CLUSTER-D-002-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-002-01)、[TC-CLUSTER-D-002-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-002-02)。

## LOG-CLUSTER-D-003 · 分组字段移除与残留过滤

按当前字段过滤可分组字段。

- 类型：atomic；上级总览：LOG-CLUSTER-003；优先级：P1。
- 具体分支：`const filterGroupList`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/index.tsx:272](../../../src/views/retrieve-v3/search-result/log-clustering/index.tsx#L272)。
- 用例：[TC-CLUSTER-D-003-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-003-01)、[TC-CLUSTER-D-003-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-003-02)。

## LOG-CLUSTER-D-004 · 聚类显式查询与配置变化

操作数据与请求数据通过operateType分流。

- 类型：atomic；上级总览：LOG-CLUSTER-002；优先级：P0。
- 具体分支：`const handleFingerOperate`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/index.tsx:252](../../../src/views/retrieve-v3/search-result/log-clustering/index.tsx#L252)。
- 用例：[TC-CLUSTER-D-004-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-004-01)、[TC-CLUSTER-D-004-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-004-02)。

## LOG-CLUSTER-D-005 · 规则JSON导入格式与原配置保留

JSON对象值必须含placeholder/rule，导入替换当前列表。

- 类型：atomic；上级总览：LOG-CLUSTER-005；优先级：P1。
- 具体分支：`const inputFileEvent`。
- 源码：[src/views/retrieve-v3/search-result/template-manage/index.tsx:79](../../../src/views/retrieve-v3/search-result/template-manage/index.tsx#L79)。
- 用例：[TC-CLUSTER-D-005-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-005-01)、[TC-CLUSTER-D-005-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-005-02)。

## LOG-CLUSTER-D-006 · 规则导出空集与编码

空规则禁止导出；非空序列化placeholder/rule。

- 类型：atomic；上级总览：LOG-CLUSTER-005；优先级：P1。
- 具体分支：`const handleExportRule`。
- 源码：[src/views/retrieve-v3/search-result/template-manage/index.tsx:116](../../../src/views/retrieve-v3/search-result/template-manage/index.tsx#L116)。
- 用例：[TC-CLUSTER-D-006-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-006-01)、[TC-CLUSTER-D-006-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-006-02)。

## LOG-CLUSTER-D-007 · 模板切换、重置与保存对象

重置回当前模板ruleList；保存绑定regex_template_id。

- 类型：atomic；上级总览：LOG-CLUSTER-005；优先级：P1。
- 具体分支：`const handleReset`。
- 源码：[src/views/retrieve-v3/search-result/template-manage/index.tsx:111](../../../src/views/retrieve-v3/search-result/template-manage/index.tsx#L111)。
- 用例：[TC-CLUSTER-D-007-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-007-01)、[TC-CLUSTER-D-007-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-007-02)。

## LOG-CLUSTER-D-008 · 策略提交态与配置入口

策略提交状态独立记录并影响操作区。

- 类型：atomic；上级总览：LOG-CLUSTER-006；优先级：P1。
- 具体分支：`handleStrategySubmitStatus`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/index.tsx:123](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/index.tsx#L123)。
- 用例：[TC-CLUSTER-D-008-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-008-01)、[TC-CLUSTER-D-008-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-008-02)。

## LOG-CLUSTER-D-009 · 模式备注trim与分组值归属

备注trim后提交，group_by与行分组值按位置对应。

- 类型：atomic；上级总览：LOG-CLUSTER-004；优先级：P1。
- 具体分支：`const updateRemark`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/log-table/content-table/remark-edit-tip/index.tsx:146](../../../src/views/retrieve-v3/search-result/log-clustering/log-table/content-table/remark-edit-tip/index.tsx#L146)。
- 用例：[TC-CLUSTER-D-009-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-009-01)、[TC-CLUSTER-D-009-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-009-02)。

## LOG-CLUSTER-D-010 · 同比自定义Nh格式与关闭

只接受数字+h，重复数值复用选项，关闭发送0。

- 类型：atomic；上级总览：LOG-CLUSTER-003；优先级：P1。
- 具体分支：`const handleEnterCompared`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/quick-filter/time-compare/index.tsx:111](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/quick-filter/time-compare/index.tsx#L111)。
- 用例：[TC-CLUSTER-D-010-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-010-01)、[TC-CLUSTER-D-010-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-010-02)。

## LOG-CLUSTER-D-011 · 维度变化二次确认与顺序无关

排序后比较维度集合，改变集合才提示影响备注/告警。

- 类型：atomic；上级总览：LOG-CLUSTER-003；优先级：P0。
- 具体分支：`const submitPopover`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/quick-filter/dimension-split/index.tsx:119](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/quick-filter/dimension-split/index.tsx#L119)。
- 用例：[TC-CLUSTER-D-011-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-011-01)。

## LOG-CLUSTER-D-012 · 聚类分组平铺筛选排序与下载

group/flatten 切换；表头筛选排序；下载按当前 displayMode 导 CSV。

- 类型：atomic；上级总览：LOG-CLUSTER-003；优先级：P1。
- 具体分支：`handleDisplayTypeChange`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/log-table/index.tsx:628](../../../../src/views/retrieve-v3/search-result/log-clustering/log-table/index.tsx#L628)。
- 用例：[TC-CLUSTER-D-012-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-012-01)、[TC-CLUSTER-D-012-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-012-02)。

## LOG-CLUSTER-D-013 · 首次开启字段过滤预览与提交

须预览成功、配置未变且预览非空才提交 createClusteringConfig。

- 类型：atomic；上级总览：LOG-CLUSTER-001；优先级：P0。
- 具体分支：`handleConfirmSubmit`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/quick-open-cluster/cluster-access/index.tsx:120](../../../../src/views/retrieve-v3/search-result/log-clustering/quick-open-cluster/cluster-access/index.tsx#L120)。
- 用例：[TC-CLUSTER-D-013-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-013-01)、[TC-CLUSTER-D-013-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-013-02)。

## LOG-CLUSTER-D-014 · 规则占位符预览与其他索引集去重

debug 预览占位符；从其他索引集 replace 或合并去重。

- 类型：atomic；上级总览：LOG-CLUSTER-005；优先级：P1。
- 具体分支：`mergeAndDeduplicate`。
- 源码：[src/components/import-from-other-index-set/index.tsx:163](../../../../src/components/import-from-other-index-set/index.tsx#L163)。
- 用例：[TC-CLUSTER-D-014-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-014-01)、[TC-CLUSTER-D-014-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-014-02)。

## LOG-CLUSTER-D-015 · 策略新建查看编辑删除与行级启停

索引级策略 CRUD；行内改 owners 和 pattern 策略开关。

- 类型：atomic；上级总览：LOG-CLUSTER-006；优先级：P1。
- 具体分支：`handleAddNewStrategy`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/strategy/config-item/index.tsx:169](../../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/strategy/config-item/index.tsx#L169)。
- 用例：[TC-CLUSTER-D-015-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-015-01)、[TC-CLUSTER-D-015-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-015-02)。

## LOG-CLUSTER-D-016 · 空状态分词缺失与临时分组

无 text/无分词/启动失败分子状态；临时分组只改 requestData.group_by。

- 类型：atomic；上级总览：LOG-CLUSTER-001；优先级：P1。
- 具体分支：`isHaveAnalyzed`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/empty-cluster/index.tsx:53](../../../../src/views/retrieve-v3/search-result/log-clustering/empty-cluster/index.tsx#L53)。
- 用例：[TC-CLUSTER-D-016-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-016-01)、[TC-CLUSTER-D-016-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-016-02)。

## LOG-CLUSTER-D-017 · 聚类模板列表重命名与删除

左列表选模板；重命名保存名称；删除走 deleteTemplate。

- 类型：atomic；上级总览：LOG-CLUSTER-005；优先级：P1。
- 具体分支：`deleteTemplateRef`。
- 源码：[src/views/retrieve-v3/search-result/template-manage/template-list/template-item/index.tsx:62](../../../../src/views/retrieve-v3/search-result/template-manage/template-list/template-item/index.tsx#L62)。
- 用例：[TC-CLUSTER-D-017-01](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-017-01)、[TC-CLUSTER-D-017-02](../../测试用例/模块细节/CLUSTER.md#tc-cluster-d-017-02)。
