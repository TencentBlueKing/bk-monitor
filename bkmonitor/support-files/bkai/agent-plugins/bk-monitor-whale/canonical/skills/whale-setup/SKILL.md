---
name: whale-setup
description: 引导用户完成蓝鲸监控小鲸 MCP Anywhere 的首次个人令牌配置与连通性核验（无浏览器 Cookie 预热依赖）。
---

# 蓝鲸监控小鲸首次配置指引（`whale-setup`）

当用户首次安装插件、遇到 401/403 鉴权报错，或询问如何配置监控小鲸个人令牌时，按以下步骤引导：

## 1. 获取个人访问令牌（One Token）

请用户前往所在环境的蓝鲸认证中心（BKAUTH）申请 **API 用途** 的个人访问令牌：

- 参考地址（以管理员提供的实际环境地址为准）：`https://bkauth.example.com/web/dashboard/token/realms/blueking/personal-tokens?audience=gateway%3A*%2Fapi%3A*%2Cmcp%3A*`
- 复制生成的个人令牌时，**不要附带 `Bearer ` 前缀**。
- 确认当前蓝鲸账号已加入监控小鲸 MCP Anywhere 试点白名单（若返回 403 且提示未开通访问权限，请联系平台管理员开通）。

## 2. 按宿主填入令牌

- **WorkBuddy（专家 / 企业连接器）**：在插件或连接器授权弹窗中填入 `BK_MONITOR_TOKEN`，凭据由本机宿主客户端保存（具体存储方式由宿主客户端管理），切勿写入代码仓库。
- **Cursor**：通过宿主环境变量或权限为 `0600` 的仓库外本地环境变量文件注入 `BK_MONITOR_TOKEN`（避免在交互式命令行历史中直接明文 `export`），然后重启或刷新 MCP 连接。
- **Codex**：在运行环境中通过无回显方式读取并注入 `BK_MONITOR_TOKEN`（例如 `read -rs BK_MONITOR_TOKEN && export BK_MONITOR_TOKEN`），插件通过 `bearer_token_env_var` 自动读取。
- **Claude Code**：在插件安装/配置向导中填写敏感项 `BK_MONITOR_TOKEN`（由宿主 `userConfig` 敏感项配置管理）。

## 3. 连通性自检

配置完成后，直接调用 `whale_list_spaces`（参数 `{}`）：

- 返回当前账号 `account.username` 与可访问业务清单，即表示令牌、网关与 IAM 权限全部就绪。
- 监控小鲸全部工具均在后端进程内执行，**无需先在浏览器中打开监控页面预热 Cookie**。
- 严禁让用户在对话中直接粘贴明文令牌，也不要在输出中回显任何令牌片段。
