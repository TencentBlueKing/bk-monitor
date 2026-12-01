# 字段配置与统计分析

[返回总览](../README.md) · [测试用例](../测试用例/FIELDS.md) · [流程图源](../流程图/FIELDS.mmd)

## 职责与入口

字段元数据 → 字段选择/别名 → 配置保存 → 结果展示；字段选择 → 统计接口 → 图与数值。

入口：`检索页字段栏及配置弹窗`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["字段元数据"]
  N1["字段选择/别名"]
  N2["配置保存"]
  N3["结果展示；字段选择"]
  N4["统计接口"]
  N5["图与数值"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
  N4 --> N5
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-FIELDS-001 显示字段与配置方案

- 功能路径：选择 time、service、log，保存一套字段配置后切换再恢复。
- 输出与验收预期：字段顺序及显示集合恢复，字段配置关联当前索引/场景。
- 异常/边界：删除或重命名配置后刷新；预期：已删除配置不继续作为有效选择，重命名与服务端一致。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-001-N](../测试用例/FIELDS.md#tc-fields-001-n)、[TC-FIELDS-001-E](../测试用例/FIELDS.md#tc-fields-001-e)。

### LOG-FIELDS-002 字段别名和真实字段

- 功能路径：把 service 别名改为服务名，在字段过滤与显示中使用。
- 输出与验收预期：显示名变化，查询真实字段保持 service，不把别名误作接口字段。
- 异常/边界：别名为空、重复或与其他真实字段同名；预期：遵守校验结果；失败不显示保存成功，查询字段不串位。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-002-N](../测试用例/FIELDS.md#tc-fields-002-n)、[TC-FIELDS-002-E](../测试用例/FIELDS.md#tc-fields-002-e)。

### LOG-FIELDS-003 字段 Top 值及分布

- 功能路径：分析 status、service，切换统计图和过滤条件。
- 输出与验收预期：统计值与 DATA-LOG 对应子集一致，过滤和时间参数与主查询一致。
- 异常/边界：分析空值、嵌套字段或无结果字段；预期：空态可解释，旧字段图不残留；字符串与数字类型处理正确。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-003-N](../测试用例/FIELDS.md#tc-fields-003-n)、[TC-FIELDS-003-E](../测试用例/FIELDS.md#tc-fields-003-e)。

### LOG-FIELDS-004 字段统计作用域与缓存

- 功能路径：先分析索引 A 的同名字段，再切 B 分析。
- 输出与验收预期：元数据和统计结果按作用域更新。
- 异常/边界：切换期间让 A 的字段响应最后返回；预期：B 不被 A 的字段类型、别名或配置覆盖。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-004-N](../测试用例/FIELDS.md#tc-fields-004-n)、[TC-FIELDS-004-E](../测试用例/FIELDS.md#tc-fields-004-e)。

### LOG-FIELDS-005 字段模板导出

- 功能路径：将当前字段模板导出为 JSON。
- 输出与验收预期：导出内容保留 name、display_fields、sort_list 及索引身份，文件名前缀 log-field-。
- 异常/边界：非模板模式或无选中模板；预期：列表模式不出现导出；无选中项不生成空文件。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-005-N](../测试用例/FIELDS.md#tc-fields-005-n)、[TC-FIELDS-005-E](../测试用例/FIELDS.md#tc-fields-005-e)。

### LOG-FIELDS-006 字段配置导入

- 功能路径：导入字段模板 JSON 并创建/更新配置。
- 输出与验收预期：合法 JSON 创建新模板；失败后通过重载保留原配置。
- 异常/边界：非法 JSON、缺字段或接口失败；预期：解析失败提示正确 JSON；结构异常不覆盖本地原配置。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FIELDS-006-N](../测试用例/FIELDS.md#tc-fields-006-n)、[TC-FIELDS-006-E](../测试用例/FIELDS.md#tc-fields-006-e)。

## 源码与接口

- [src/views/retrieve-v2/field-filter-comp/index.tsx](../../src/views/retrieve-v2/field-filter-comp/index.tsx#L27)
- [src/views/retrieve-v2/field-filter-comp/field-analysis.tsx](../../src/views/retrieve-v2/field-filter-comp/field-analysis.tsx#L27)
- [src/views/retrieve-v2/field-filter-comp/update/field-alias.vue](../../src/views/retrieve-v2/field-filter-comp/update/field-alias.vue#L1)
- [src/store/services/field-metadata.service.js](../../src/store/services/field-metadata.service.js#L5)
- [src/services/retrieve.ts](../../src/services/retrieve.ts#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[12个细项](模块细节/FIELDS.md)与[24条样本用例](../测试用例/模块细节/FIELDS.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
