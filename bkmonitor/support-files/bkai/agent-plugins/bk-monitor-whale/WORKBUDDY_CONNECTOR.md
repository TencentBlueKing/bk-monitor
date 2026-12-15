# WorkBuddy 专家与企业连接器接入指南

本文说明如何在 WorkBuddy 中以 **个人专家插件（`workbuddy-expert`）** 或 **企业连接器（`workbuddy-connector`）** 两种方式接入蓝鲸监控小鲸 MCP Anywhere。

## 服务端前置条件

1. 监控后端已完成数据库迁移（`ai_whale` `0003_whale_mcp_anywhere`）。
2. 已配置监控后端环境变量：
   - `AI_WHALE_ANYWHERE_ENABLED=True`
   - `AI_WHALE_ANYWHERE_PILOT_USERS` 按租户显式配置试点账号白名单（默认 fail-closed，不接受 `*` 通配）
   - `AI_WHALE_ANYWHERE_WEB_BASE_URL` 配置为当前环境的监控平台 HTTPS 入口（用于生成并校验同源 `web_url`）
3. 已启动队列消费与补偿任务：
   - Celery Worker 消费 `AI_WHALE_ANYWHERE_QUEUE`（默认 `celery_whale_mcp`）
   - 后台运行 `python manage.py whale_mcp_dispatch` 负责 `queued` 任务兜底派发与失联租约对账
4. 已通过 `python manage.py sync_apigw` 同步并发布 `bk-monitor-{stage}-ai-whale` MCP Server（默认 `is_public: false`，不会在公共 MCP 市场暴露；其底层的 7 个个人令牌 API 资源会按网关个人态规则同步为 `isPublic: true` / `allowApplyPermission: true`，但全部接口在监控后端均经过个人态 JWT 强校验、试点账号白名单、`AI_WHALE_ANYWHERE_ENABLED` 开关、fail-closed 限流与 IAM 细粒度权限门禁兜底）。

## 方式一：WorkBuddy 个人专家安装

1. 使用 `scripts/build_plugins.py` 传入目标环境的 `--mcp-url` 与 `--token-doc-url`，构建 `bk-monitor-whale-workbuddy-expert.zip`。
2. 在 WorkBuddy 中导入该专家 ZIP 包。
3. 首次启用时，按弹窗中的 `tokenSchema` 指引打开蓝鲸认证中心（BKAUTH）申请 **API 用途**个人访问令牌，粘贴到 `BK_MONITOR_TOKEN`（不要带 `Bearer ` 前缀）。
4. 直接点击第一条快捷提示词触发 `whale_list_spaces`，确认返回本人账号与已授权业务清单即可开始值班巡检与告警排查。

## 方式二：WorkBuddy 企业连接器上架

1. 使用 `scripts/build_plugins.py` 构建 `bk-monitor-whale-workbuddy-connector.zip`，解压后包含：
   - `mcp.json`（Streamable HTTP 端点与 `Authorization: Bearer ${BK_MONITOR_TOKEN}` 模板）
   - `token-schema.json`（个人令牌引导弹窗配置）
   - `skills/SKILL.md`（全 10 类场景与 7 工具排查规范）
   - `icon.svg`（纯净矢量图标）
2. 管理员在 WorkBuddy 企业连接器后台上传配置，成员安装后只需填入个人 BKAUTH 令牌即可使用。

## 网页端与多端联动边界

- 在 WorkBuddy / IDE 中通过 `whale_ask` 创建或续聊的个人会话会写入监控小鲸个人历史，并在响应中附带监控平台 `web_url`。
- 打开该 `web_url` 会定位到对应业务空间，并在监控小鲸历史会话列表中看到该会话；**现有监控前端页面暂不会仅根据 URL 中的 `session_code` 自动选中并展开会话**，需在网页端小鲸历史列表中手动点选继续查看。
