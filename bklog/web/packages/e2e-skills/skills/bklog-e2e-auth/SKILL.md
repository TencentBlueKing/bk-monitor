---
name: bklog-e2e-auth
description: 已授权的 BKOP 自测需要登录态时发现 get_login_cookie MCP、验证并注入 Token。Mock、公开页面和仅整理文档时不调用。
---

# bklog-e2e-auth

按 [MCP 认证契约](../../docs/mcp-auth.md) 执行。先检查工具实时 schema；无有效 Cookie 时调用 get_login_cookie，默认不传 rtx。Token 保持原样，不回显、不写 .cookie 或项目设置；通过私有 0600 临时文件传给 BKLOG_E2E_MCP_FILE。超时/取消先 inspect，不自动重试。执行结束清理临时文件。只能把真实 MCP 返回标为 mcp，认证失败则 blocked，不伪造登录态或响应。

本 Skill 中的相对路径以 Skill 文件目录解析；命令中的脚本路径需转换为安装包绝对路径。
