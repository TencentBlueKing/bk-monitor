# SOURCE：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含12个细项、23条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["集群类型及搜索"]
  N1["连接和节点属性"]
  N2["可见范围及存储"]
  N3["保存或数据链路"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-SOURCE-D-001 · ES/Doris页签、开关和列表隔离

集群类型页签由useClusterType控制。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P0。
- 具体分支：`handleTabClick`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:141](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L141)。
- 用例：[TC-SOURCE-D-001-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-001-01)、[TC-SOURCE-D-001-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-001-02)。

## LOG-SOURCE-D-002 · 集群IPv6补全搜索

IPv6搜索先补全，与普通关键字包含搜索不同。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P0。
- 具体分支：`const completeIPv6Address`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:358](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L358)。
- 用例：[TC-SOURCE-D-002-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-002-01)、[TC-SOURCE-D-002-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-002-02)。

## LOG-SOURCE-D-003 · 集群名称、地址、创建人大小写搜索

trim后普通关键字统一小写匹配多字段，过滤在搜索前。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P1。
- 具体分支：`const searchCallback`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:314](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L314)。
- 用例：[TC-SOURCE-D-003-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-003-01)、[TC-SOURCE-D-003-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-003-02)。

## LOG-SOURCE-D-004 · 平台集群、不可编辑资源动作

新索引需可编辑且非平台，编辑/删除另有可编辑门槛。

- 类型：atomic；上级总览：LOG-SOURCE-002；优先级：P0。
- 具体分支：`disabled={!props.row.is_editable || props.row.is_platform}`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:846](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L846)。
- 用例：[TC-SOURCE-D-004-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-004-01)、[TC-SOURCE-D-004-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-004-02)。

## LOG-SOURCE-D-005 · 集群列配置与拖动布局

列配置与固定必需列分开维护。

- 类型：atomic；上级总览：LOG-SOURCE-002；优先级：P1。
- 具体分支：`const handleSettingChange`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:523](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L523)。
- 用例：[TC-SOURCE-D-005-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-005-01)、[TC-SOURCE-D-005-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-005-02)。

## LOG-SOURCE-D-006 · 集群删除失败及列表身份

删除确认按当前资源处理。

- 类型：atomic；上级总览：LOG-SOURCE-002；优先级：P1。
- 具体分支：`const handleDelete`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/index.tsx:487](../../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L487)。
- 用例：[TC-SOURCE-D-006-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-006-01)、[TC-SOURCE-D-006-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-006-02)。

## LOG-SOURCE-D-007 · 数据链路集群映射与空依赖

链路ID列表映射对应集群展示名。

- 类型：atomic；上级总览：LOG-SOURCE-003；优先级：P1。
- 具体分支：`filterLinkInformation(row)`。
- 源码：[src/views/manage/manage-data-link/manage-data-link-conf/index.vue:69](../../../src/views/manage/manage-data-link/manage-data-link-conf/index.vue#L69)。
- 用例：[TC-SOURCE-D-007-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-007-01)、[TC-SOURCE-D-007-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-007-02)。

## LOG-SOURCE-D-008 · 数据链路新建与编辑入口

新建和编辑使用独立路由上下文。

- 类型：atomic；上级总览：LOG-SOURCE-003；优先级：P1。
- 具体分支：`editConfig(item)`。
- 源码：[src/views/manage/manage-data-link/manage-data-link-conf/index.vue:250](../../../src/views/manage/manage-data-link/manage-data-link-conf/index.vue#L250)。
- 用例：[TC-SOURCE-D-008-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-008-01)、[TC-SOURCE-D-008-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-008-02)。

## LOG-SOURCE-D-009 · 集群名称50字符与首字符校验

名称支持字母数字下划线连字符，首位不能为连字符。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P0。
- 具体分支：`{0,49}`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx:149](../../../src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx#L149)。
- 用例：[TC-SOURCE-D-009-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-009-01)。

## LOG-SOURCE-D-010 · 连通性测试与密码占位

先校验表单，******转空保留服务端密码语义，成功再查节点属性。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P0。
- 具体分支：`const handleTestConnect`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx:359](../../../src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx#L359)。
- 用例：[TC-SOURCE-D-010-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-010-01)、[TC-SOURCE-D-010-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-010-02)。

## LOG-SOURCE-D-011 · 冷热节点属性去重与实例计数

相同attr:value聚合计数，冷热选项恢复各自身份。

- 类型：atomic；上级总览：LOG-SOURCE-002；优先级：P1。
- 具体分支：`const dealWithHotColdData`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx:414](../../../src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx#L414)。
- 用例：[TC-SOURCE-D-011-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-011-01)、[TC-SOURCE-D-011-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-011-02)。

## LOG-SOURCE-D-012 · 可见范围与当前租户

多租户附加current_tenant，其他可见范围独立配置。

- 类型：atomic；上级总览：LOG-SOURCE-002；优先级：P0。
- 具体分支：`const visibleScopeOptions`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx:200](../../../src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx#L200)。
- 用例：[TC-SOURCE-D-012-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-012-01)、[TC-SOURCE-D-012-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-012-02)。

## LOG-SOURCE-D-013 · 数据链路空间切换回写

切换空间只回写 bk_biz_id；集群列表为页面级一次加载，无级联重载。

- 类型：atomic；上级总览：LOG-SOURCE-003；优先级：P1。
- 具体分支：`handleSelectSpaceChange`。
- 源码：[src/views/manage/manage-data-link/manage-data-link-conf/config-dialog.vue:270](../../../../src/views/manage/manage-data-link/manage-data-link-conf/config-dialog.vue#L270)。
- 用例：[TC-SOURCE-D-013-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-013-01)、[TC-SOURCE-D-013-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-013-02)。

## LOG-SOURCE-D-014 · 保留天数与冷热配置重置

默认天数不能大于最大天数；关闭冷热剥离 hot/warm 字段；关闭侧栏重置表单。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P1。
- 具体分支：`daySelectAddToDisable`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx:626](../../../../src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx#L626)。
- 用例：[TC-SOURCE-D-014-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-014-01)、[TC-SOURCE-D-014-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-014-02)。

## LOG-SOURCE-D-015 · 接入指引企微群与未保存离开

一键拉群调 createWeWork；负责人合并不可删基础成员；未保存关闭需确认。

- 类型：atomic；上级总览：LOG-SOURCE-001；优先级：P1。
- 具体分支：`handleCreateAGroup`。
- 源码：[src/views/manage-v2/es-cluster/cluster-manage/intro-panel.tsx:80](../../../../src/views/manage-v2/es-cluster/cluster-manage/intro-panel.tsx#L80)。
- 用例：[TC-SOURCE-D-015-01](../../测试用例/模块细节/SOURCE.md#tc-source-d-015-01)、[TC-SOURCE-D-015-02](../../测试用例/模块细节/SOURCE.md#tc-source-d-015-02)。
