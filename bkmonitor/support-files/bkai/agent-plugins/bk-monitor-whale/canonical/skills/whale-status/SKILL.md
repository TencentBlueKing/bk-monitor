---
name: whale-status
description: 查看当前蓝鲸监控小鲸连接状态、已认证账号、可访问业务范围以及进行中的异步排查会话。
---

# 查看监控小鲸状态（`whale-status`）

当用户询问“我现在连的是哪个环境/账号”“我有哪些进行中的小鲸任务”“刚才的分析跑完了吗”时：

1. 调用 `whale_list_sessions(include_spaces=true, page=1, page_size=10)`：
   - 展示当前认证账号 `account.username`、环境 stage、已授权空间数量。
   - 列出最近的监控小鲸个人会话（`session_code`、业务、`state`、`active_request_id`、`updated_at`）。
2. 如果用户询问某条进行中的异步分析（`active_request_id` 非空）：
   - 调用 `whale_get_session(request_id=<active_request_id>)` 返回当前阶段进度（`progress.stage`、`progress.steps`、`progress.active_tool`、`progress.tool_calls_completed`、`poll_after_seconds`），或在已完成时呈现完整结论与 `artifacts`。
3. 如发现存在误提交或不再需要的 `queued`/`running` 任务，可提示用户确认后调用 `whale_cancel_run(request_id=...)` 精确取消。
