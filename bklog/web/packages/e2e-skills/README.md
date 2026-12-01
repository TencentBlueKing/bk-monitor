# BKLog E2E Skills

从 `.aafe` 提取的独立自测模块：TAPD → BKOP 在线场景 → MCP 登录 Cookie → Playwright；或者本地页面 → 严格 API Mock → YAML 交互与断言。Node.js ≥ 20。无需 AAFE CLI，不读取 `packages/web-v1`。

## 运行时与私有数据

- **可提交**：本包 `bin/`、`lib/`（含 `lib/mock-runner`）、`templates/`、`examples/demo`（合成验收）。
- **不提交**：业务 cases / mock 放在产品目录 `bklog/web/.aafe/.docs/architecture-chema/`，各 worktree 手动导入。
- 产品入口：`npm run e2e:mock` / `npm run e2e:doctor`（见 `bklog/web/package.json`）。
- AAFE：`aafe test --local-mock --run` 调用同一 `e2e:mock`；不会自动拷贝 `.aafe/.docs`。

## 安装

在本目录安装依赖并安装浏览器：

```sh
npm install --ignore-scripts
npx playwright install chromium
npm test
```

分发：在本目录执行 `npm pack`；接收项目执行 `npm install --save-dev /path/to/bklog-e2e-skills-0.1.0.tgz`。执行 `npx bklog-e2e install /absolute/path/to/project --cursor` 可安装技能和可选 Cursor Rule。已有目标目录会拒绝覆盖。然后执行命令输出的 `npm --prefix <project>/.e2e-skills install --ignore-scripts`。

也可以直接 `node bin/cli.mjs install /absolute/path/to/project`。安装器只复制明确的发布文件，并生成 `.agents/skills/bklog-*` 入口；不会修改现有 package.json、MCP 配置或个人配置。安装后的完整运行包在 `.e2e-skills`。卸载时移除该目录、本模块四个 skill 入口及可选 `bklog-e2e.mdc`；先保存自定义用例和报告。

`.codex-plugin/plugin.json` 提供插件结构入口，支持该格式的宿主可导入整个目录；Rules 不会被 Codex 插件自动加载，因此相同约束也写在 Skills 中。

## 本地合成验收

两个终端分别执行：

```sh
node examples/demo/server.mjs
```

```sh
npm run check
npm run test:demo
```

这是用于验收模块安装、Mock、YAML 和浏览器执行链的合成页面，不是 BKLog 产品测试。覆盖模式切换、展示开关、JSON、纳秒字符串及管理表单冲突响应。

## BKLog 项目本地测试

复制 `templates/local.config.json`、`local.case.yaml`、`responses.json` 到同一测试目录。根据当前源码/页面填写选择器，按本次接口契约补齐合成 Mock。模板故意包含不可执行占位符，校验不会把它当作已完成用例。

在产品 `bklog/web`：

```sh
# 1) 手动导入私有 cases/mock 到 .aafe/.docs/architecture-chema/
npm run e2e:doctor
npm run e2e:mock -- --help
# 完整 mock 会拉起 npm run dev:e2e（web-v2）
npm run e2e:mock -- --ids=APP-001
```

配置式运行器（templates / examples）仍可用：

```sh
bklog-e2e validate /absolute/path/to/local.config.json
bklog-e2e run /absolute/path/to/local.config.json
```

`e2e:mock` 会按需启动 `dev:e2e`；配置式 `run` 不替项目启动 Webpack。确认 `appdev.woa.com` 解析到回环地址，以及 `local.settings.e2e.*` / `BKLOG_E2E_DEV` 与项目脚本一致。Mock 模式不获取 Token、不访问真实后端。

## BKOP 在线测试

复制 `templates/online.config.json` 和 `online.case.yaml`。先由 Agent 读取 TAPD 自测描述，填写 evidence/scenario/kind 及完整业务 URL；或填写 Space ID、索引 ID（检索场景）和明确的 route。不能拿历史样例 ID 代替本次环境。完整 URL 原样保留 hash/query，不拼接其他用例路由。在线配置只接受 `https://bklog.bkop.woa.com`。

MCP 是外部依赖，详见 [MCP 认证](docs/mcp-auth.md)。经授权的在线测试才获取凭据。宿主调用 `get_login_cookie`，将原始 MCP 响应安全写入权限为 0600 的临时 JSON，以 `BKLOG_E2E_MCP_FILE` 传递文件路径（不是 Token 值）。已有有效 MCP Cookie 可复用，不重复触发构建。

```sh
bklog-e2e validate /absolute/path/to/online.config.json
BKLOG_E2E_MCP_FILE=/private/path/mcp-result.json bklog-e2e run /absolute/path/to/online.config.json
```

结束后删除临时凭据文件。在线运行只接受 MCP 返回结构，故障降级需在 Agent 明确诊断后使用独立浏览器流程，不能把普通 Cookie 伪装成 MCP 成功。

## 产物与边界

每次运行在包目录 `.runs/run-*/` 产生独立 Playwright 配置和 `summary.json`，包含模式、认证来源、用例 ID、状态、耗时和进程退出码。在线报告不写原始错误、响应正文、trace、视频或截图，避免带出凭据；排障按 MCP 文档走。不能把 schema 校验或合成验收写成产品通过。

- [来源、调整与未打包内容](docs/extraction.md)
- [TAPD 在线环境契约](docs/online.md)
- [MCP 配置和 Token 传递](docs/mcp-auth.md)
- [Local Mock 契约](docs/local-mock.md)
- [YAML 用例格式与细粒度要求](docs/yaml.md)
