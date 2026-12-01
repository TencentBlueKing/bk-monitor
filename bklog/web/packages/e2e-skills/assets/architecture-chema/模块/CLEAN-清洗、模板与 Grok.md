# 清洗、模板与 Grok

[返回总览](../README.md) · [测试用例](../测试用例/CLEAN.md) · [流程图源](../流程图/CLEAN.mmd)

## 职责与入口

原始样例 → 清洗规则/Grok → 调试预览 → 保存配置/模板 → 关联采集及同步。

入口：`/#/manage/clean-list/list、clean-templates/list、grok-manage`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["原始样例"]
  N1["清洗规则/Grok"]
  N2["调试预览"]
  N3["保存配置/模板"]
  N4["关联采集及同步"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-CLEAN-001 清洗解析与字段设置

- 功能路径：用 JSON 和分隔符样例配置当前支持的清洗方式，预览后保存。
- 输出与验收预期：提取字段和值与样例对应，时间字段和类型随保存回显。
- 异常/边界：用缺字段、格式错误、多行样例预览；预期：错误明确定位，失败不沿用上次成功预览当作本次结果。
- 优先级：P0；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-001-N](../测试用例/CLEAN.md#tc-clean-001-n)、[TC-CLEAN-001-E](../测试用例/CLEAN.md#tc-clean-001-e)。

### LOG-CLEAN-002 清洗草稿与关闭

- 功能路径：保存/恢复清洗暂存内容，再对测试采集项关闭清洗。
- 输出与验收预期：暂存关联当前采集项；关闭操作对应 destroy_clean。
- 异常/边界：切采集项后恢复草稿或关闭失败；预期：不恢复其他项草稿；失败不显示已关闭。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-002-N](../测试用例/CLEAN.md#tc-clean-002-n)、[TC-CLEAN-002-E](../测试用例/CLEAN.md#tc-clean-002-e)。

### LOG-CLEAN-003 模板增删改与引用

- 功能路径：创建清洗模板，修改名称/规则，查询关联采集后删除测试模板。
- 输出与验收预期：模板详情与引用列表准确，删除遵守后端引用限制。
- 异常/边界：删除被使用的模板或取消确认；预期：引用限制明确，取消不执行删除，不影响关联采集配置。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-003-N](../测试用例/CLEAN.md#tc-clean-003-n)、[TC-CLEAN-003-E](../测试用例/CLEAN.md#tc-clean-003-e)。

### LOG-CLEAN-004 模板同步与导出

- 功能路径：选择测试模板的关联采集项同步，并使用模板导出入口。
- 输出与验收预期：同步范围仅包含选择项，导出模板内容与当前版本一致。
- 异常/边界：部分采集同步失败；预期：能识别失败对象，不把部分成功显示为全部成功。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-004-N](../测试用例/CLEAN.md#tc-clean-004-n)、[TC-CLEAN-004-E](../测试用例/CLEAN.md#tc-clean-004-e)。

### LOG-CLEAN-005 Grok 管理与调试

- 功能路径：创建自定义 Grok 模式，输入固定日志调试，编辑后再次检验。
- 输出与验收预期：匹配字段与样例一致，列表搜索能找到新模式，编辑结果生效。
- 异常/边界：非法模式、重名、未匹配日志，随后修正重试；预期：错误与不匹配可辨，不保留过时调试结果；修正后可继续。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-005-N](../测试用例/CLEAN.md#tc-clean-005-n)、[TC-CLEAN-005-E](../测试用例/CLEAN.md#tc-clean-005-e)。

### LOG-CLEAN-006 清洗模板导入校验

- 功能路径：导出一个测试模板并导入，在新模板详情比较 clean_type、etl_params、etl_fields。
- 输出与验收预期：生成独立模板且保留配置结构，原模板不被覆盖。
- 异常/边界：分别导入非法 JSON、缺少 etl_fields 或不支持的 clean_type；预期：解析/结构校验阻止提交，不产生不完整模板。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-006-N](../测试用例/CLEAN.md#tc-clean-006-n)、[TC-CLEAN-006-E](../测试用例/CLEAN.md#tc-clean-006-e)。

### LOG-CLEAN-007 独立清洗列表

- 功能路径：在独立清洗列表查询、分页，并从列表新建、编辑、删除。
- 输出与验收预期：查询参数与页码进入 clean/cleanList；新建/编辑跳对应路由；删除确认后调 deleteParsing。
- 异常/边界：查询失败、删除取消或删除接口失败；预期：失败展示 500 空态且不等于空列表；取消无请求；失败保留原行。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLEAN-007-N](../测试用例/CLEAN.md#tc-clean-007-n)、[TC-CLEAN-007-E](../测试用例/CLEAN.md#tc-clean-007-e)。

## 源码与接口

- [src/views/manage-v2/log-clean/create-clean.tsx](../../src/views/manage-v2/log-clean/create-clean.tsx#L27)
- [src/views/manage-v2/log-clean/create-temp-clean.tsx](../../src/views/manage-v2/log-clean/create-temp-clean.tsx#L27)
- [src/views/manage-v2/log-clean/clean-template/list.tsx](../../src/views/manage-v2/log-clean/clean-template/list.tsx#L27)
- [src/views/manage-v2/grok-manage/index.tsx](../../src/views/manage-v2/grok-manage/index.tsx#L27)
- [src/services/clean.js](../../src/services/clean.js#L28)
- [src/services/grok.js](../../src/services/grok.js#L28)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`clean`、`grok`、`collect`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[17个细项](模块细节/CLEAN.md)与[34条样本用例](../测试用例/模块细节/CLEAN.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
