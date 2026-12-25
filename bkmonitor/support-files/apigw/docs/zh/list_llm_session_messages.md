### 功能描述

按会话查询 Agent 问答，按需展开单轮执行过程和工具详情。三种模式均返回小鲸消息列表。

- API 网关 `POST /app/apm/list_llm_session_messages/`
- SaaS `POST /apm/llm/list_session_messages/`

### 请求参数

| 字段名 | 类型 | 必选 | 描述 |
| --- | --- | --- | --- |
| bk_biz_id | int | 是 | 业务 ID |
| app_name | string | 是 | APM 应用名称 |
| mode | string | 是 | `session` 查询问答，`process` 展开执行过程，`tool` 查看工具详情 |
| session_id | string | `session` 必选 | 会话 ID |
| trace_id | string | `process`、`tool` 必选 | 当前轮次的 `links[].trace_id` |
| span_id | string | `tool` 必选 | 工具执行的 Span ID，取自 `process` 返回的 `links[].tool_span_id` |
| offset | int | 否 | 跳过的 Trace 数，默认 `0`，不能为负数 |
| limit | int | 否 | 每页 Trace 数，默认 `20`，范围 `1～30` |
| start_time | int | 否 | 开始时间，秒级 Unix 时间戳，与 `end_time` 同时传入 |
| end_time | int | 否 | 结束时间，秒级 Unix 时间戳，不能早于 `start_time` |

### 请求参数示例

**打开会话**。以只读模式按 `links[].trace_id` 分轮展示问答，轮次状态取 `links[].status`。缺少问题或最终回复时，只展示本轮已有消息。

仅 `session` 支持分页和时间筛选。首屏返回最近的轮次，页内从早到晚排列。只要 `has_more=true`，即使本页为空，也可将 `offset` 增加 `limit`，把更早的一页插到列表开头。

```json
{"bk_biz_id": 2, "app_name": "demo", "mode": "session", "session_id": "session-1"}
```

**展开执行过程**。一次获取本轮的思考内容、中间回复和工具调用摘要。将过程消息插入最终回复之前，缺少最终回复时接在问题之后。单条 Trace 达到 `10,000` 个 Span 时，`process` 返回错误。

```json
{"bk_biz_id": 2, "app_name": "demo", "mode": "process", "trace_id": "t1"}
```

**查看工具详情**。仅对 `content_state=deferred` 的调用请求详情。按 `message_id` 更新原消息，保留模型定位信息，缺失或为空的字段沿用原值。首次返回的工具结果插入对应调用之后。

```json
{"bk_biz_id": 2, "app_name": "demo", "mode": "tool", "trace_id": "t1", "span_id": "s1"}
```

### 响应参数

业务未开启 LLM 观测、应用没有 LLM 服务或未查到消息时，`messages` 和 `links` 都为空列表。

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| result | bool | 请求是否成功 |
| code | int | 返回码，`0` 表示成功 |
| message | string | 提示或错误信息 |
| data.mode | string | 本次查询模式 |
| data.messages | list | 按展示顺序排列的小鲸消息列表 |
| data.links | list | 消息与 Trace、Span 的对应关系，按消息 ID 关联 |
| data.has_more | bool | 是否还有更早的轮次，仅 `session` 返回 |

#### messages 元素

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| message_id | string | 消息 ID，与 `id` 相同 |
| role | string | `user` 用户、`assistant` 助手、`reasoning` 思考、`tool` 工具 |
| status | string | 消息状态，`complete` 已完成、`error` 失败 |
| content | string/list | 消息正文，思考内容为字符串列表 |
| created_at | string | `session` 中提问和回复分别取调用开始和结束时间，采用 ISO 8601 格式（UTC） |
| tool_calls | list | 含 `id`、`type=function` 和 `function`。后者含 `name`、字符串 `arguments`，可选 `description`、`function_type` |
| tool_call_id | string | 工具结果对应的 `tool_calls[].id` |
| duration | number | 工具耗时，单位为毫秒 |
| error | string | 工具执行失败时的错误信息，如有则返回 |

#### links 元素

工具调用无法匹配到唯一执行记录时，`process` 只返回 `assistant` 调用消息。小鲸默认显示“执行中”，请对 `content_state=unmatched` 的调用显示“未采集”并隐藏详情入口。

| 字段名 | 类型 | 描述 |
| --- | --- | --- |
| message_id | string | 对应的消息 ID。工具调用和结果共用一条记录，此处为调用消息 ID |
| trace_id | string | 所属 Trace ID |
| span_id | string | 消息来源 Span ID，`process` 中指向模型，`tool` 中指向工具 |
| status | string | `session` 中的轮次状态，`complete` 已完成、`error` 失败、`stop` 无最终回复 |
| agent_span_id | string | 过程消息所属的 Agent 调用 Span ID |
| parent_agent_span_id | string | 子 Agent 对应的上级 Agent 调用 Span ID |
| parent_tool_span_id | string | 委派子 Agent 的工具调用 Span ID，委派关系明确时返回 |
| output_index、part_index | int | 模型输出消息及消息内片段的下标，均从 `0` 开始 |
| tool_span_id | string | 工具执行的 Span ID |
| tool_message_id | string | 工具结果的消息 ID |
| tool_status | string | `unknown` 表示状态未知，`tool` 仍返回已采集的结果。仅当此字段缺失时，使用工具结果消息的 `status` 判断成败 |
| content_state | string | `unmatched` 未匹配工具、`deferred` 详情待加载、`loaded` 详情已加载 |

### 响应示例

以下 `process` 响应中，工具已执行成功。查看结果时，用 `trace_id=t1` 和 `span_id=s1` 请求 `tool`。

```json
{
  "result": true, "code": 0, "message": "",
  "data": {
    "mode": "process",
    "messages": [
      {
        "id": "t1/s1/call", "message_id": "t1/s1/call", "role": "assistant", "status": "complete", "content": "",
        "tool_calls": [{"id": "t1/s1/call", "type": "function", "function": {"name": "get_time", "arguments": "{}"}}]
      },
      {
        "id": "t1/s1/result", "message_id": "t1/s1/result", "role": "tool", "status": "complete", "content": "",
        "tool_call_id": "t1/s1/call", "duration": 12
      }
    ],
    "links": [
      {
        "message_id": "t1/s1/call", "trace_id": "t1", "span_id": "model-1",
        "agent_span_id": "agent-1", "output_index": 0, "part_index": 0,
        "tool_span_id": "s1", "tool_message_id": "t1/s1/result", "content_state": "deferred"
      }
    ]
  }
}
```
