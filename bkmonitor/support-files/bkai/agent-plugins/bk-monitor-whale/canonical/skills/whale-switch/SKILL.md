---
name: whale-switch
description: 在多个已授权的蓝鲸监控业务或负数空间之间切换当前排查上下文，或切换到既有监控小鲸个人会话。
---

# 切换排查业务或会话（`whale-switch`）

当用户需要切换目标业务/空间（支持正数 CMDB 业务 ID 与负数容器/研发项目空间 ID）或切换既有小鲸会话时：

1. **切换业务/空间**：
   - 先调用 `whale_list_spaces(keyword=<用户关键词>)` 核实目标空间的精确 `bk_biz_id` 与 `space_name`。
   - 若命中多个空间，完整列出候选 `bk_biz_id`、`space_name`、`space_uid` 请用户选择；绝不盲猜默认业务。
   - 明确向用户确认后续巡检与提问将使用的 `bk_biz_id`，并在后续调用 `whale_get_duty_brief` / `whale_get_alert_evidence` / `whale_ask` 时显式传入该 `bk_biz_id`。
2. **切换既有会话**：
   - 调用 `whale_list_sessions(bk_biz_id=<目标业务>)` 列出该业务下属于当前用户的历史小鲸会话。
   - 用户选定后，使用对应 `session_code` 调用 `whale_get_session` 读取摘要，或调用 `whale_ask(session_code=..., message=..., idempotency_key=...)` 继续排查。
   - 若用户要求彻底开启新主题，调用 `whale_ask(new_session=true, bk_biz_id=..., ...)` 开启独立会话。
