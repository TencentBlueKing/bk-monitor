# GREP：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含7个细项、11条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["挂载及主检索事件"]
  N1["字段与Grep语句"]
  N2["Blob请求和分页"]
  N3["结果高亮"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-GREP-D-001 · 挂载wait/reload/idle三态

主检索中等待，字段存在立即重查，无字段结束等待。

- 类型：atomic；上级总览：LOG-GREP-001；优先级：P0。
- 具体分支：`resolveGrepMountAction`。
- 源码：[src/views/retrieve-v3/grep/resolve-grep-request.ts:13](../../../src/views/retrieve-v3/grep/resolve-grep-request.ts#L13)。
- 用例：[TC-GREP-D-001-01](../../测试用例/模块细节/GREP.md#tc-grep-d-001-01)。

## LOG-GREP-D-002 · 检索事件的类型过滤

只处理boolean，索引ID事件被忽略。

- 类型：atomic；上级总览：LOG-GREP-001；优先级：P0。
- 具体分支：`shouldHandleSearchingChange`。
- 源码：[src/views/retrieve-v3/grep/resolve-grep-request.ts:26](../../../src/views/retrieve-v3/grep/resolve-grep-request.ts#L26)。
- 用例：[TC-GREP-D-002-01](../../测试用例/模块细节/GREP.md#tc-grep-d-002-01)。

## LOG-GREP-D-003 · 字段切换与Grep语句回车

修改字段/语句重置结果及offset并同步URL。

- 类型：atomic；上级总览：LOG-GREP-002；优先级：P1。
- 具体分支：`handleFieldChange`。
- 源码：[src/views/retrieve-v3/grep/index.tsx:262](../../../src/views/retrieve-v3/grep/index.tsx#L262)。
- 用例：[TC-GREP-D-003-01](../../测试用例/模块细节/GREP.md#tc-grep-d-003-01)、[TC-GREP-D-003-02](../../测试用例/模块细节/GREP.md#tc-grep-d-003-02)。

## LOG-GREP-D-004 · 高亮输入不等于Grep过滤

searchValue仅触发页面高亮，grepQuery经另一入口请求。

- 类型：atomic；上级总览：LOG-GREP-001；优先级：P1。
- 具体分支：`handleSearchUpdate`。
- 源码：[src/views/retrieve-v3/grep/index.tsx:247](../../../src/views/retrieve-v3/grep/index.tsx#L247)。
- 用例：[TC-GREP-D-004-01](../../测试用例/模块细节/GREP.md#tc-grep-d-004-01)。

## LOG-GREP-D-005 · 大小写、正则与全词匹配

三种匹配选项设置共享高亮器。

- 类型：atomic；上级总览：LOG-GREP-001；优先级：P1。
- 具体分支：`handleMatchModeUpdate`。
- 源码：[src/views/retrieve-v3/grep/index.tsx:254](../../../src/views/retrieve-v3/grep/index.tsx#L254)。
- 用例：[TC-GREP-D-005-01](../../测试用例/模块细节/GREP.md#tc-grep-d-005-01)、[TC-GREP-D-005-02](../../测试用例/模块细节/GREP.md#tc-grep-d-005-02)。

## LOG-GREP-D-006 · 100条分页边界与offset

只有恰好100条保留has_more；更多按100递增offset。

- 类型：atomic；上级总览：LOG-GREP-002；优先级：P0。
- 具体分支：`list.length === 100`。
- 源码：[src/views/retrieve-v3/grep/index.tsx:198](../../../src/views/retrieve-v3/grep/index.tsx#L198)。
- 用例：[TC-GREP-D-006-01](../../测试用例/模块细节/GREP.md#tc-grep-d-006-01)、[TC-GREP-D-006-02](../../测试用例/模块细节/GREP.md#tc-grep-d-006-02)。

## LOG-GREP-D-007 · Blob解析失败与取消

Blob按业务result判定，取消不作为普通错误。

- 类型：atomic；上级总览：LOG-GREP-003；优先级：P0。
- 具体分支：`readBlobRespToJson(resp.data)`。
- 源码：[src/views/retrieve-v3/grep/index.tsx:195](../../../src/views/retrieve-v3/grep/index.tsx#L195)。
- 用例：[TC-GREP-D-007-01](../../测试用例/模块细节/GREP.md#tc-grep-d-007-01)、[TC-GREP-D-007-02](../../测试用例/模块细节/GREP.md#tc-grep-d-007-02)。
