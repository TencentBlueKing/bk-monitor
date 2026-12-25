### 功能描述

**首屏只加载会话问答。** 用户展开某一轮时加载执行过程，再点击工具时加载该次调用的参数和结果。三个操作共用一个接口，通过 `mode` 选择返回内容。

| 用户操作 | mode | 请求依据 | 返回内容 |
| --- | --- | --- | --- |
| 打开会话 | `session` | 会话 ID | 一页问答和每轮状态 |
| 展开一轮 | `process` | 本轮的 Trace ID | 思考片段、中间回复和工具摘要 |
| 查看工具 | `tool` | 本轮的 Trace ID 和工具 Span ID | 参数、结果和已采集的错误信息 |

### 请求地址

| 调用入口 | 方法 | 路径 | 权限 |
| --- | --- | --- | --- |
| SaaS | POST | `/apm/llm/list_session_messages/` | 目标 APM 应用的查看权限 |
| API 网关 | POST | `/app/apm/list_llm_session_messages/` | 调用方应用需获得接口授权 |

### 请求参数

#### 公共参数

| 字段名 | 类型 | 必选 | 描述 |
| --- | --- | --- | --- |
| bk_biz_id | int | 是 | 业务 ID |
| app_name | string | 是 | APM 应用名称 |
| mode | string | 是 | `session`、`process` 或 `tool` |

#### 会话问答（session）

只有 `session` 支持分页和时间筛选。每轮对应一条 Trace，分页单位为轮次。

| 字段名 | 类型 | 必选 | 描述 |
| --- | --- | --- | --- |
| session_id | string | 是 | 会话 ID |
| offset | int | 否 | 跳过的轮数，默认 `0`，最小为 `0` |
| limit | int | 否 | 每页轮数，默认 `20`，范围为 `1～30` |
| start_time | int | 否 | 开始时间，秒级 Unix 时间戳，与 `end_time` 同时传入 |
| end_time | int | 否 | 结束时间，秒级 Unix 时间戳，不能早于 `start_time` |

#### 执行过程（process）

| 字段名 | 类型 | 必选 | 描述 |
| --- | --- | --- | --- |
| trace_id | string | 是 | 取自 `session` 响应中本轮的 `links[].trace_id` |

#### 工具详情（tool）

从 `process` 响应中找到目标调用。以下参数都取自该调用对应的同一条 `links` 记录。

| 字段名 | 类型 | 必选 | 来源 | 用途 |
| --- | --- | --- | --- | --- |
| trace_id | string | 是 | `trace_id` | 限定当前轮次 |
| span_id | string | 是 | `tool_span_id` | 定位工具执行记录 |
| model_span_id | string | 否 | `span_id` | 工具缺少名称或参数时，按调用 ID 从发起模型的输出中补齐 |

### 请求参数示例

#### 打开会话（session）

**先取最近一页问答。** 示例查询会话 `session-1`，使用默认分页参数。

```json
{
  "bk_biz_id": 2,
  "app_name": "demo",
  "mode": "session",
  "session_id": "session-1"
}
```

#### 展开单轮执行过程（process）

**只请求用户选中的一轮。** 从会话响应中取出该轮的 `trace_id`，例如 `t1`。

```json
{
  "bk_biz_id": 2,
  "app_name": "demo",
  "mode": "process",
  "trace_id": "t1"
}
```

#### 查看工具详情（tool）

**仅在用户点击待加载的工具时请求详情。** 示例中，模型 `model-1` 发起调用，工具 `tool-1` 执行调用。

```json
{
  "bk_biz_id": 2,
  "app_name": "demo",
  "mode": "tool",
  "trace_id": "t1",
  "span_id": "tool-1",
  "model_span_id": "model-1"
}
```

### 响应参数

#### 响应结构

**用 `messages` 渲染消息，用 `links` 定位轮次和工具。** 三种模式共用小鲸的 `IMessageApi[]` 格式。合并消息后，调用 `@blueking/chat-helper` 提供的 `transferMessageApi2Message` 即可交给小鲸展示。

```ts
import { transferMessageApi2Message, type IMessageApi } from '@blueking/chat-helper'

const toChatMessages = (messages: IMessageApi[]) => messages.map(transferMessageApi2Message)
```

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| result | bool | 请求是否成功 |
| code | int | 返回码，`0` 表示成功 |
| message | string | 提示或错误信息 |
| data | object | 本次查询的结果 |
| data.mode | string | 本次请求的模式 |
| data.messages | list | 按展示顺序排列的小鲸消息 |
| data.links | list | 消息与 Trace、Span 的关联记录 |
| data.has_more | bool | 是否还有更早的轮次，仅 `session` 返回 |

业务未开启 LLM 观测、应用没有 LLM 服务或查不到消息时，`messages` 和 `links` 均为空列表。

#### 消息字段（messages）

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| id | string | 小鲸消息标识，与 `message_id` 相同 |
| message_id | string | 稳定的消息 ID，用于关联和更新消息 |
| role | string | `user` 用户、`assistant` 助手、`reasoning` 思考、`tool` 工具 |
| status | string | 消息状态，`complete` 已完成、`error` 失败 |
| content | string/list | 思考内容为字符串列表，其他消息为字符串。工具摘要的结果正文为空字符串 |
| created_at | string | 仅问答消息返回。提问取调用开始时间，回复取结束时间，均为 ISO 8601 格式的 UTC 时间 |
| tool_calls | list | 助手发起的工具调用 |
| tool_call_id | string | 工具结果对应的 `tool_calls[].id` |
| duration | number | 工具执行耗时，单位为毫秒 |
| error | string | 工具执行失败时采集到的错误信息 |

#### 工具调用字段（messages[].tool_calls）

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| id | string | 关联工具结果的调用 ID |
| type | string | 固定为 `function` |
| function | object | 工具名称、参数和可选的描述信息 |
| function.name | string | 工具名称 |
| function.arguments | string | 调用参数。待加载时为空字符串，对象参数按 JSON 序列化 |
| function.description | string | 工具描述，采集到时返回 |
| function.function_type | string | 工具类型，可取 `function`、`skill`、`mcp` 或 `subagent` |

#### 关联字段（links）

**按 ID 关联，不能按数组下标配对。** 工具调用和结果共用一条关联记录，分别通过 `message_id` 和 `tool_message_id` 定位。

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| message_id | string | 对应的消息 ID。工具调用取助手发起调用的消息 ID |
| trace_id | string | 本轮的 Trace ID |
| span_id | string | 消息来源。问答取主调用或模型，过程取发起模型，详情取执行工具 |
| status | string | 轮次状态，仅 `session` 返回。取值为 `complete` 已完成、`error` 失败或 `stop` 无最终回复 |
| agent_span_id | string | 过程消息所属的 Agent 调用实例 |
| parent_agent_span_id | string | 子 Agent 的上级 Agent 调用实例 |
| parent_tool_span_id | string | 委派子 Agent 的工具 Span ID，委派关系明确时返回 |
| output_index | int | 模型输出消息的下标，从 `0` 开始 |
| part_index | int | 该输出消息内的片段下标，从 `0` 开始 |
| tool_span_id | string | 已匹配的工具执行 Span ID |
| tool_message_id | string | 工具结果消息 ID |
| tool_status | string | `unknown` 表示未采集到明确的执行状态。此时即使有结果正文，也不能据此判定成功 |
| content_state | string | 工具详情的加载状态，取值见下表 |

#### 工具详情的加载状态

| content_state | 含义 | 前端操作 |
| --- | --- | --- |
| `deferred` | 已定位工具执行记录 | 显示工具摘要，用户展开时请求 `tool` |
| `loaded` | 已加载工具详情 | 按消息 ID 更新原消息，再次展开时复用结果 |
| `unmatched` | 缺少唯一匹配的工具执行记录 | 保留模型发起的调用，标为“未匹配”，隐藏详情入口 |

小鲸默认把没有结果的调用显示为“执行中”。回放历史记录时，优先依据 `content_state` 和 `tool_status` 区分未匹配和状态未知的调用。

### 响应示例

#### 会话问答（session）

**按 `trace_id` 将问题和最终回复归到同一轮。** 示例中的两条消息都属于 `t1`。缺少问题或回复时，只展示实际返回的消息。

- **首屏顺序**　接口选取最近的轮次，页内按时间从早到晚排列。
- **加载更早记录**　当 `has_more=true` 时，将 `offset` 增加 `limit`，把下一页插到列表开头。即使本页消息为空，也以 `has_more` 为准。

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "mode": "session",
    "messages": [
      {
        "id": "t1/user",
        "message_id": "t1/user",
        "role": "user",
        "content": "现在几点？",
        "status": "complete",
        "created_at": "2025-01-01T00:00:00+00:00"
      },
      {
        "id": "t1/assistant",
        "message_id": "t1/assistant",
        "role": "assistant",
        "content": "现在是 8 点。",
        "status": "complete",
        "created_at": "2025-01-01T00:00:05+00:00"
      }
    ],
    "links": [
      {
        "message_id": "t1/user",
        "trace_id": "t1",
        "span_id": "agent-1",
        "status": "complete"
      },
      {
        "message_id": "t1/assistant",
        "trace_id": "t1",
        "span_id": "agent-1",
        "status": "complete"
      }
    ],
    "has_more": false
  }
}
```

#### 执行过程（process）

**把过程消息插入本轮最终回复之前。** 缺少最终回复时，接在用户问题之后。示例中的工具耗时 12 毫秒，参数和结果正文留到查看详情时加载。

单轮过程一次返回，不分页。单条 Trace 达到 10,000 个 Span 时，接口返回错误，避免展示不完整的过程。

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "mode": "process",
    "messages": [
      {
        "id": "t1/tool-1/call",
        "message_id": "t1/tool-1/call",
        "role": "assistant",
        "content": "",
        "status": "complete",
        "tool_calls": [
          {
            "id": "t1/tool-1/call",
            "type": "function",
            "function": {
              "name": "get_time",
              "arguments": ""
            }
          }
        ]
      },
      {
        "id": "t1/tool-1/result",
        "message_id": "t1/tool-1/result",
        "role": "tool",
        "content": "",
        "status": "complete",
        "tool_call_id": "t1/tool-1/call",
        "duration": 12.0
      }
    ],
    "links": [
      {
        "message_id": "t1/tool-1/call",
        "trace_id": "t1",
        "span_id": "model-1",
        "output_index": 0,
        "part_index": 0,
        "agent_span_id": "agent-1",
        "tool_span_id": "tool-1",
        "content_state": "deferred",
        "tool_message_id": "t1/tool-1/result"
      }
    ]
  }
}
```

#### 工具详情（tool）

**按 `message_id` 原位替换工具摘要。** 示例中的调用和结果沿用 `process` 返回的两个消息 ID，更新后可见调用参数和结果 `08:00`。

如果摘要中还没有结果消息，将首次返回的结果插到对应调用之后。保留原过程记录中的模型定位信息。

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "mode": "tool",
    "messages": [
      {
        "id": "t1/tool-1/call",
        "message_id": "t1/tool-1/call",
        "role": "assistant",
        "content": "",
        "status": "complete",
        "tool_calls": [
          {
            "id": "t1/tool-1/call",
            "type": "function",
            "function": {
              "name": "get_time",
              "arguments": "{\"zone\":\"UTC+8\"}"
            }
          }
        ]
      },
      {
        "id": "t1/tool-1/result",
        "message_id": "t1/tool-1/result",
        "role": "tool",
        "content": "08:00",
        "status": "complete",
        "tool_call_id": "t1/tool-1/call",
        "duration": 12.0
      }
    ],
    "links": [
      {
        "trace_id": "t1",
        "span_id": "tool-1",
        "message_id": "t1/tool-1/call",
        "tool_span_id": "tool-1",
        "content_state": "loaded",
        "tool_message_id": "t1/tool-1/result"
      }
    ]
  }
}
```
