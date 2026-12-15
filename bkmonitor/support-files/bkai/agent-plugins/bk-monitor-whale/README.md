# 蓝鲸监控小鲸 Multi-Host Agent Plugins（MCP Anywhere）

本目录维护**蓝鲸监控小鲸（Monitor Whale）**的单一权威插件定义与多端确定性构建脚本，一次维护即可产出 5 类宿主安装包，并保持仓库内零环境耦合、零内网域名与零静态凭据。

## 支持宿主（5 类）

| 构建目标 | 适用宿主 | 认证机制 | 关键特性 |
| --- | --- | --- | --- |
| `workbuddy-expert` | WorkBuddy 个人专家 | `x-workbuddy.auth.tokenSchema` 弹窗配置 `BK_MONITOR_TOKEN` | 预置 3 个 `quickPrompts` + 专家代理规范 + `show_widget` 渲染 `artifacts[]` |
| `workbuddy-connector` | WorkBuddy 企业连接器 | `token-schema.json` + `streamableHttp` | 适合企业管理员统一上架与免手工配置分发 |
| `cursor` | Cursor IDE (>= 2.6.0) | `${env:BK_MONITOR_TOKEN}` | 含 `.cursor-plugin`、`rules/` 与 4 个同步 `skills/` |
| `codex` | Codex CLI / App | `bearer_token_env_var: BK_MONITOR_TOKEN` | 含 `.agents/plugins/marketplace.json` 与 4 个同步 `skills/` |
| `claude` | Claude Code | `userConfig.BK_MONITOR_TOKEN` (`sensitive: true`) | 安装向导密文录入，不落盘明文配置 |

## 相比传统专家连接器的核心增强

1. **零浏览器预热**：全部 7 个工具与后端 66 个观测工具均在监控平台进程内以用户验证态身份执行，不再依赖先打开网页写入 `bkoauth` Cookie。
2. **全 10 类观测能力与快慢路径分流**：
   - 快路径（不调内层大模型）：`whale_list_spaces`、`whale_get_duty_brief`（去重精确统计 + 防注入播报）、`whale_get_alert_evidence`（单跳并发拉取告警事实、时间线、策略快照、通用趋势图摘要、独立诊断、实例/Trace/日志摘要）。
   - 慢路径（幂等异步执行）：`whale_ask` + `whale_get_session` + `whale_cancel_run` + `whale_list_sessions`，完整复用 Hermes + AG-UI 能力并支持 Web/MCP 个人会话互通。
3. **结构化可视化产物（`artifacts[]`）**：后端按当前用户重新校验权限与摘要后输出 Generative UI 产物，WorkBuddy 宿主优先调用 `show_widget` 渲染交互卡片，Cursor/Codex/Claude 自动降级为清晰 Markdown 表格与要点。

## 目录结构

```text
bk-monitor-whale/
├── canonical/
│   ├── spec.json                  # 单一权威元数据、7 工具、10 场景与 3 条快捷提示词
│   └── skills/                    # 4 个统一 Skill（bk-monitor-whale / whale-setup / whale-status / whale-switch）
├── assets/whale.svg               # 纯矢量图标（无二进制截图）
├── scripts/build_plugins.py       # 参数化确定性打包与安全扫描器
├── tests/test_agent_plugins.py    # 离线 Schema / 确定性 / 安全扫描单测
├── README.md
└── WORKBUDDY_CONNECTOR.md
```

## 参数化构建（输出至仓库外目录）

```bash
# 1. 仅校验源码规范与开源卫生
python3 scripts/build_plugins.py --check-source

# 2. 按目标环境参数构建全部 5 个宿主 ZIP 包及 checksums.json（输出必须位于仓库外）
python3 scripts/build_plugins.py \
  --mcp-url "https://apigw.example.com/api/bk-apigateway/prod/api/v2/mcp-servers/bk-monitor-prod-ai-whale/mcp/" \
  --token-doc-url "https://bkauth.example.com/web/dashboard/token/realms/blueking/personal-tokens?audience=gateway%3A*%2Fapi%3A*%2Cmcp%3A*" \
  --environment prod \
  --out-dir /tmp/bk-monitor-whale-dist
```

## 验证边界说明

- **离线可验证**：`test_agent_plugins.py` 验证五端 Manifest 结构、7 工具与 10 场景覆盖、构建确定性（相同参数二次打包 SHA-256 一致）、无未批准域名/凭据/软链/路径穿越。
- **需真实环境验证**：各端（WorkBuddy / Cursor / Codex / Claude）首次安装与 BKAUTH 个人令牌端到端连通，须在对应环境完成 `sync_apigw`、配置试点白名单与启动 `whale_mcp_dispatch` 后实测确认。
