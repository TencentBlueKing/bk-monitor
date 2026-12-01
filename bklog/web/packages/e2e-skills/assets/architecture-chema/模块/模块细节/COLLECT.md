# COLLECT：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含15个细项、30条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["类型与创建身份"]
  N1["目标及采集配置"]
  N2["清洗和存储"]
  N3["下发状态及重试"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-COLLECT-D-001 · 采集类型决定向导步骤

普通采集、第三方接入、自定义上报及脱敏使用不同步骤。

- 类型：atomic；上级总览：LOG-COLLECT-001；优先级：P1。
- 具体分支：`const thirdLogStep`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/index.tsx:80](../../../src/views/manage-v2/log-collection/components/create-operation/index.tsx#L80)。
- 用例：[TC-COLLECT-D-001-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-001-01)、[TC-COLLECT-D-001-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-001-02)。

## LOG-COLLECT-D-002 · 向导跳步保存、放弃与失败

有修改询问保存；saveOnly成功才切步，取消分支是放弃修改并切步。

- 类型：atomic；上级总览：LOG-COLLECT-005；优先级：P0。
- 具体分支：`const handleStepChange`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/index.tsx:302](../../../src/views/manage-v2/log-collection/components/create-operation/index.tsx#L302)。
- 用例：[TC-COLLECT-D-002-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-002-01)、[TC-COLLECT-D-002-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-002-02)。

## LOG-COLLECT-D-003 · 主机路径与黑名单编辑

路径和排除列表通过不同处理器写入采集参数。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`const handleUpdateBlacklist`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx:421](../../../src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx#L421)。
- 用例：[TC-COLLECT-D-003-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-003-01)、[TC-COLLECT-D-003-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-003-02)。

## LOG-COLLECT-D-004 · Windows事件过滤与普通文件隔离

winevent有独立事件内容匹配与过滤参数。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`handleWineventlogRequestData`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx:1237](../../../src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx#L1237)。
- 用例：[TC-COLLECT-D-004-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-004-01)、[TC-COLLECT-D-004-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-004-02)。

## LOG-COLLECT-D-005 · 容器配置的命名空间与节点类型

容器配置转换按collector_type和有效namespace处理。

- 类型：atomic；上级总览：LOG-COLLECT-003；优先级：P0。
- 具体分支：`transformContainerConfigItem`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx:540](../../../src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx#L540)。
- 用例：[TC-COLLECT-D-005-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-005-01)、[TC-COLLECT-D-005-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-005-02)。

## LOG-COLLECT-D-006 · 克隆名称和配置身份

克隆生成_clone名称并使用新资源流程。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`const cloneName =`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx:667](../../../src/views/manage-v2/log-collection/components/create-operation/step2-configuration.tsx#L667)。
- 用例：[TC-COLLECT-D-006-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-006-01)、[TC-COLLECT-D-006-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-006-02)。

## LOG-COLLECT-D-007 · 第三方ES先选集群再选索引

ES无集群时阻止添加数据源。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`const handleAddDataSource`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-bk-data-collection.tsx:626](../../../src/views/manage-v2/log-collection/components/create-operation/step2-bk-data-collection.tsx#L626)。
- 用例：[TC-COLLECT-D-007-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-007-01)、[TC-COLLECT-D-007-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-007-02)。

## LOG-COLLECT-D-008 · 第三方接入空索引与时间字段

先验证基本信息及索引非空，再按ES/非ES构造参数。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`const handleSave`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-bk-data-collection.tsx:649](../../../src/views/manage-v2/log-collection/components/create-operation/step2-bk-data-collection.tsx#L649)。
- 用例：[TC-COLLECT-D-008-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-008-01)、[TC-COLLECT-D-008-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-008-02)。

## LOG-COLLECT-D-009 · 存储天数、副本和分片上界

上限由集群setup_config决定，不是全局固定值。

- 类型：atomic；上级总览：LOG-COLLECT-005；优先级：P0。
- 具体分支：`const formRules`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx:222](../../../src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx#L222)。
- 用例：[TC-COLLECT-D-009-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-009-01)、[TC-COLLECT-D-009-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-009-02)。

## LOG-COLLECT-D-010 · 冷热分层天数与retention联动

热数据天数不能超过保留天数。

- 类型：atomic；上级总览：LOG-COLLECT-005；优先级：P1。
- 具体分支：`热数据天数不能大于过期时间`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx:248](../../../src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx#L248)。
- 用例：[TC-COLLECT-D-010-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-010-01)、[TC-COLLECT-D-010-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-010-02)。

## LOG-COLLECT-D-011 · 存储ES/Doris和自定义上报分流

Doris配置与普通ES、自定义上报保存链路分别处理。

- 类型：atomic；上级总览：LOG-COLLECT-005；优先级：P1。
- 具体分支：`if (isDorisMode.value)`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx:668](../../../src/views/manage-v2/log-collection/components/create-operation/step4-storage.tsx#L668)。
- 用例：[TC-COLLECT-D-011-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-011-01)、[TC-COLLECT-D-011-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-011-02)。

## LOG-COLLECT-D-012 · 创建权限未决与申请资源

创建权限请求与申请数据构建分开。

- 类型：atomic；上级总览：LOG-COLLECT-001；优先级：P0。
- 具体分支：`checkCreateAuth`。
- 源码：[src/views/manage-v2/log-collection/hook/useCollectList.ts:90](../../../src/views/manage-v2/log-collection/hook/useCollectList.ts#L90)。
- 用例：[TC-COLLECT-D-012-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-012-01)、[TC-COLLECT-D-012-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-012-02)。

## LOG-COLLECT-D-013 · 主机与容器下发状态计数

成功/失败/运行中分别统计，容器有独立状态处理。

- 类型：atomic；上级总览：LOG-COLLECT-006；优先级：P0。
- 具体分支：`const calcTabNum`。
- 源码：[src/views/manage-v2/log-collection/components/business-comp/step3/collect-issued-slider.tsx:234](../../../src/views/manage-v2/log-collection/components/business-comp/step3/collect-issued-slider.tsx#L234)。
- 用例：[TC-COLLECT-D-013-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-013-01)、[TC-COLLECT-D-013-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-013-02)。

## LOG-COLLECT-D-014 · 失败单项/批量重试与失败回滚

单项和批量构造不同失败ID集合，重试失败恢复状态。

- 类型：atomic；上级总览：LOG-COLLECT-004；优先级：P0。
- 具体分支：`const handleRestart`。
- 源码：[src/views/manage-v2/log-collection/components/business-comp/step3/collect-issued-slider.tsx:565](../../../src/views/manage-v2/log-collection/components/business-comp/step3/collect-issued-slider.tsx#L565)。
- 用例：[TC-COLLECT-D-014-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-014-01)、[TC-COLLECT-D-014-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-014-02)。

## LOG-COLLECT-D-015 · 自定义上报配置与普通采集分离

自定义上报使用独立配置组件，后续存储另一步。

- 类型：atomic；上级总览：LOG-COLLECT-007；优先级：P1。
- 具体分支：`setup(`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step2-custom-report.tsx:56](../../../src/views/manage-v2/log-collection/components/create-operation/step2-custom-report.tsx#L56)。
- 用例：[TC-COLLECT-D-015-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-015-01)、[TC-COLLECT-D-015-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-015-02)。

## LOG-COLLECT-D-016 · 段日志多行规则校验与保存

段日志校验 multiline_pattern/max_lines/timeout，失败阻断保存；非段日志会剔除这些字段。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`validate`。
- 源码：[src/views/manage-v2/log-collection/components/business-comp/step2/line-rule-config.tsx:109](../../../../src/views/manage-v2/log-collection/components/business-comp/step2/line-rule-config.tsx#L109)。
- 用例：[TC-COLLECT-D-016-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-016-01)、[TC-COLLECT-D-016-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-016-02)。

## LOG-COLLECT-D-017 · 附加标签有效性

Key 存在时 Value 不能为空，失败 emit validate-error。

- 类型：atomic；上级总览：LOG-COLLECT-002；优先级：P1。
- 具体分支：`validateLabels`。
- 源码：[src/views/manage-v2/log-collection/components/business-comp/step2/container-collection/append-log-tags.tsx:74](../../../../src/views/manage-v2/log-collection/components/business-comp/step2/container-collection/append-log-tags.tsx#L74)。
- 用例：[TC-COLLECT-D-017-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-017-01)、[TC-COLLECT-D-017-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-017-02)。

## LOG-COLLECT-D-018 · 分组新建重命名删除与地址联动

点击分组写 query.indexSetId；新建/重命名调 add/updateIndexGroup；删除后回全部。

- 类型：atomic；上级总览：LOG-COLLECT-001；优先级：P1。
- 具体分支：`handleItem`。
- 源码：[src/views/manage-v2/log-collection/components/list-main/left-list.tsx:92](../../../../src/views/manage-v2/log-collection/components/list-main/left-list.tsx#L92)。
- 用例：[TC-COLLECT-D-018-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-018-01)、[TC-COLLECT-D-018-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-018-02)。

## LOG-COLLECT-D-019 · 已有采集项新增移除与停用过滤

左右栏在 added/existing/removed 间切换；隐藏停用传 exclude_not_data。

- 类型：atomic；上级总览：LOG-COLLECT-008；优先级：P0。
- 具体分支：`handleConfirm`。
- 源码：[src/views/manage-v2/log-collection/components/list-main/add-existing-collect-dialog.tsx:314](../../../../src/views/manage-v2/log-collection/components/list-main/add-existing-collect-dialog.tsx#L314)。
- 用例：[TC-COLLECT-D-019-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-019-01)、[TC-COLLECT-D-019-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-019-02)。

## LOG-COLLECT-D-020 · 列表标签用量排序列设置列宽与来源筛选

标签写入 tags 条件；用量排序需确认；列设置/列宽写入 BKLOG_COLLECT_TABLE_SETTING。

- 类型：atomic；上级总览：LOG-COLLECT-001；优先级：P1。
- 具体分支：`handleTagSubmit`。
- 源码：[src/views/manage-v2/log-collection/components/list-main/table-list/table-list-v2.tsx:1178](../../../../src/views/manage-v2/log-collection/components/list-main/table-list/table-list-v2.tsx#L1178)。
- 用例：[TC-COLLECT-D-020-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-020-01)、[TC-COLLECT-D-020-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-020-02)。

## LOG-COLLECT-D-021 · 详情页签按 type 切换

panels 按 typeKey 生成，activePanel 由 query.type 控制。

- 类型：atomic；上级总览：LOG-COLLECT-009；优先级：P1。
- 具体分支：`dynamicComponent`。
- 源码：[src/views/manage/manage-access/log-collection/collection-item/manage-collection/index.vue:63](../../../../src/views/manage/manage-access/log-collection/collection-item/manage-collection/index.vue#L63)。
- 用例：[TC-COLLECT-D-021-01](../../测试用例/模块细节/COLLECT.md#tc-collect-d-021-01)、[TC-COLLECT-D-021-02](../../测试用例/模块细节/COLLECT.md#tc-collect-d-021-02)。
