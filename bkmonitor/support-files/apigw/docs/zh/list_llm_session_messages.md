### 0x01 功能描述

首屏按会话查询问答。查看某一轮时，按 Trace ID 一次获取执行过程和工具详情。

### 0x02 请求地址

| 调用入口 | 方法 | 路径 | 权限 |
| --- | --- | --- | --- |
| SaaS | POST | `/apm/llm/list_session_messages/` | 目标 APM 应用的查看权限 |
| API 网关 | POST | `/app/apm/list_llm_session_messages/` | 调用方应用需获得接口授权 |

### 0x03 请求参数

| 字段名 | 类型 | 适用模式 | 必选 | 描述 |
| --- | --- | --- | --- | --- |
| bk_biz_id | int | 全部 | 是 | 业务 ID |
| app_name | string | 全部 | 是 | APM 应用名称 |
| mode | string | 全部 | 是 | `session` 查询问答，`process` 查询单轮执行过程及工具详情 |
| session_id | string | `session` | 是 | 会话 ID |
| trace_id | string | `process` | 是 | 本轮的 Trace ID，取自 `session` 响应的 `data.links[].trace_id` |

### 0x04 请求参数示例

#### a. 打开会话（session）

```json
{
  "bk_biz_id": 2,
  "app_name": "demo",
  "mode": "session",
  "session_id": "session-1"
}
```

#### b. 展开单轮执行过程（process）

```json
{
  "bk_biz_id": 2,
  "app_name": "demo",
  "mode": "process",
  "trace_id": "t1"
}
```

### 0x05 响应参数

#### a. 响应结构

两种模式的 `data.messages` 均采用小鲸 `@blueking/chat-helper` 的 `IMessageApi[]` 格式。`session` 另返回监控侧的 `data.links`，用于按消息 ID 定位 Trace。

监控页面提供单轮详情入口，点击后请求 `process`。将过程消息插在本轮最终回复之前，再调用小鲸的转换函数。小鲸默认收起已加载的过程，展开工具时直接展示描述、参数和结果。

```ts
import { transferMessageApi2Message, type IMessageApi } from '@blueking/chat-helper'

const toChatMessages = (messages: IMessageApi[]) => messages.map(transferMessageApi2Message)
```

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| result | bool | 请求是否成功 |
| code | int | 返回码，成功时为 `200` |
| message | string | 提示或错误信息 |
| data | object | 本次查询的结果 |
| data.messages | list | 按展示顺序排列的小鲸消息 |
| data.links | list | 仅 `session` 返回，每项包含 `message_id` 和 `trace_id` |

#### b. 消息字段（messages）

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| id | string | 小鲸消息标识，与 `message_id` 相同 |
| message_id | string | 稳定的消息 ID，用于关联和更新消息 |
| role | string | `user` 用户、`assistant` 助手、`reasoning` 思考、`tool` 工具 |
| status | string | 消息状态，`complete` 已完成、`error` 失败 |
| content | string/list | 思考内容为字符串列表，其他消息为字符串 |
| created_at | string | 仅问答消息返回。提问取调用开始时间，回复取结束时间，均为 ISO 8601 格式的 UTC 时间 |
| tool_calls | list | 助手发起的工具调用 |
| tool_call_id | string | 工具结果对应的 `tool_calls[].id` |
| duration | number | 工具执行耗时，单位为毫秒 |
| error | string | 工具执行失败时采集到的错误信息 |

#### c. 工具调用字段（messages[].tool_calls）

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| id | string | 关联工具结果的调用 ID |
| type | string | 固定为 `function` |
| function | object | 工具名称、描述、参数和类型 |
| function.name | string | 工具名称 |
| function.description | string | 优先取工具 Span 的 `gen_ai.tool.description`。为空时，按工具名从发起本次调用的模型 Span 的 `gen_ai.tool.definitions` 中取描述。两处都没有时省略 |
| function.arguments | string | 工具 Span 记录的参数。对象按 JSON 序列化，未上报时为空字符串 |
| function.function_type | string | 可选。工具类型可取 `function`、`skill`、`mcp` 或 `subagent` |

### 0x06 响应示例

#### a. 会话问答（session）

问答按轮次开始时间升序排列。按 `links[].trace_id` 将同一轮的提问和回复归组。

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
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
        "trace_id": "t1"
      },
      {
        "message_id": "t1/assistant",
        "trace_id": "t1"
      }
    ]
  }
}
```

#### b. 单轮执行过程（process）

返回思考片段、中间回复和可配对的工具调用，省略首屏已展示的终答。工具结果的 `tool_call_id` 对应 `tool_calls[].id`。

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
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
              "description": "查询指定时区的当前时间",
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
    ]
  }
}
```
