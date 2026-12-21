# AGENTS.md — `bklog/web` 项目入口、架构与基础规范

本文件面向进入 `bklog/web` 的 AI Agent 与开发者，是 `bklog/web` 模块的统一项目约束入口（涵盖初始化与定期更新、多包边界、架构分层、设计系统、高频命令、数据保护红线与外部 E2E 边界）。
冲突优先级：**用户当次明确指令 > 本文件（含数据安全红线） > 模块子文档与 Skills**。

## 项目必读技能目录

项目必读技能的唯一正文目录是 [skills/required/](skills/required/)。若本机 AAFE 或编辑器指引仍引用旧路径，以本节的仓库相对链接为准，无需创建符号链接。每次任务开始时先核对以下条件，修改前读取并执行所有命中的技能，无需用户点名。多项命中时先执行通用技能，再叠加专项要求；交付前按最终差异复核。

- **所有包及共享脚本的问题修复、功能变更** → [变更安全与回归检查](skills/required/change-safety/SKILL.md)：先复现问题或建立行为基线，最小化修改，验证目标结果、已有功能和副作用。
- **所有包及共享脚本的功能、组件或测试新增、变更、迁移和移除** → [测试用例与图谱同步维护](skills/required/test-graph-sync/SKILL.md)：同步更新或删除相关用例，复核模块测试索引、依赖关系图谱和组件图谱。
- **V3 页面布局、控件、样式或主题变更** → [设计系统](skills/required/design-system/SKILL.md)：核对设计 Token、组件规范和样式门禁。
- **V3 弹窗、抽屉、下拉、提示层或层级问题** → [浮层与 z-index 管理](skills/required/overlay-z-index/SKILL.md)：核对挂载、层级、互斥与销毁行为。

新增项目必读技能时，在 `skills/required/<技能名>/SKILL.md` 维护唯一正文，并在本节登记触发条件和链接。外部工具和用户级技能仍由各自的安装入口管理。

---

## 0. AI 初始化与任务前自动更新检查（`npx aafe update-ai`）

进入 `bklog/web` 开始新的开发任务（含存量任务与新初始化项目）前，AI 必须先执行一次 AAFE 初始化与最新版本检查：

1. **检查 `bklog/web/.aafe/scripts/check-aafe-update.mjs` 是否存在**：
   - **若已存在**：在 `bklog/web` 目录下直接运行：
     ```sh
     node .aafe/scripts/check-aafe-update.mjs
     ```
     脚本会自动检测当前是否已初始化以及 `@bkagents/agent-runtime` 是否为最新版本：
     - 若**已是最新且已初始化**：直接跳过，零副作用；
     - 若**尚未初始化或不是最新版本**：脚本自动拉取最新版 `@bkagents/agent-runtime` 并以默认选项执行 `update-ai`（无需向用户逐项确认），同时将 `last-update-time` 与当前运行时版本写入被 Git 忽略的 `.aafe/config.json`（不修改本文件，不产生多余 Git 提交）。
   - **若不存在**（说明尚未初始化，或存量环境安装的 `@bkagents/agent-runtime` 还不是最新版本）：
     先安装/拉取最新版本的 `@bkagents/agent-runtime` 包并执行 `update-ai`（禁止回退执行本地旧版 `aafe`），在 `bklog/web` 目录下运行：
     ```sh
     npx --yes @bkagents/agent-runtime@latest update-ai
     ```
     该命令会拉取最新版本并内置全默认非交互选项（**AI 执行时直接使用默认选项，无需向用户逐项确认**），同时自动生成 `.aafe/scripts/check-aafe-update.mjs` 并将 `last-update-time` 写入 `.aafe/config.json`。
2. **完成输出格式**：
   - 若本次触发了初始化或更新，AI 必须在回复中向用户输出如下固定格式的完成说明：
     ```text
     bklog/web 已经完成AGENTS更新
     ```

---

## 1. 多包总览与包管理边界

| 目录 | 定位 | 技术栈 | 包管理器与锁文件 | 默认开发端口 |
| --- | --- | --- | --- | --- |
| `packages/web-v3` | **默认主开发应用**（当前演进主线） | Vue 3 + Vite 6 + Pinia + Vue Router 4 + TDesign Vue Next + Paraglide i18n | `pnpm@10.32.1` Workspace，唯一锁文件 `bklog/web/pnpm-lock.yaml` | `4175` |
| `packages/web-v2` | **封版 Vue 2 应用**（仅对照、历史维护与同步 `master`） | Vue 2 + Webpack + Vuex + Vue Router 3 + MagicBox (`bk-magic-vue`) | `npm`，锁文件 `packages/web-v2/package-lock.json` | `8001` |
| `packages/web-v1` | 历史旧版独立包（`@blueking/log-web`） | Vue 2 + Webpack | `npm` | — |
| `scripts/` | 统一双构建、版本选择器与本地工程工具 | Node.js ESM (`>= 20`，项目固定 `26.12.1`) | `@bklog/web-tools`，共用根锁 | — |

**包管理硬约束**：
- **禁止**在 `bklog/web` 根目录执行 `npm ci`（根目录无 `package-lock.json`）。
- V1、V2 保持独立 npm 安装，禁止加入 pnpm Workspace。
- Node.js 版本以 `package.json#engines.node`（`26.12.1`）及 `.nvmrc` 为准。在 `bklog/web` 执行 `pnpm install`。根包只做命令编排，开发工具在 `scripts/package.json` 声明；V3 业务及构建依赖在 `packages/web-v3/package.json` 声明，使用 `pnpm --filter @bklog/web-v3 add <包名>` 更新。
- pnpm 10 的过滤安装仍包含根包。生产入口只安装 V3 及其构建依赖，禁止在根包声明依赖或依赖本地工具提升。调整边界后用 `pnpm check:workspace` 校验，应用构建默认执行该检查。
- 依赖变更须同步提交根锁文件，并在 `bklog/web` 执行 `pnpm install --frozen-lockfile --prod=false`。禁止绕过 Workspace 或生成 V3 独立锁文件。

---

## 2. 项目入口清单

### 2.1 Web-V3 主应用（主开发入口）
- **HTML 与启动链**：`packages/web-v3/src/index.html` → `packages/web-v3/src/main.ts` → `src/app/bootstrap/register-services.ts` → `src/app/bootstrap/start.js` → `src/app/shell/app.tsx`
- **应用装配**：`packages/web-v3/src/app/bootstrap/configure-app.ts`（统一注册指令、控件与插件顺序）、`preload.ts`（用户信息/空间列表/引导预加载）
- **构建与开发配置**：`packages/web-v3/vite.config.ts` → `vite.application.config.mjs`（源码边界插件 `application-source-boundary` 强制禁止回引 `src-native`）
- **路由入口**：`packages/web-v3/src/app/router/index.js`，按业务域拆分 `retrieve.ts`、`manage.ts`、`dashboard.ts`、`monitor.ts`
- **全局状态入口**：`packages/web-v3/src/app/state/pinia.ts` 及领域 Store：`domains/{application-store,retrieve-store,collection-store,globals-store}.ts`
- **监控嵌入式入口（APM / Trace）**：`packages/web-v3/src/app/entries/{apm.ts,trace.ts,monitor-bootstrap.ts}`，构建配置 `vite.monitor.config.ts`

### 2.2 Web-V2 封版应用
- **启动入口**：`packages/web-v2/src/main.js` → `packages/web-v2/src/app.tsx`
- **构建配置**：`packages/web-v2/webpack.config.js`

### 2.3 双版本构建与运行时切换（`RUN_WEB_VERSION`）
- **双构建脚本**：`scripts/build-web.mjs`（依次构建 V3 至 `bklog/static/dist/v3/`、构建 V2 至 `bklog/static/dist/v2/`）
- **入口拼装**：`scripts/assemble-web-index.mjs` + `scripts/index-web-version.html`（生成 `bklog/static/dist/index.html` 与 `run-web-version.js`，按 `window.RUN_WEB_VERSION` / URL 参数在运行时动态装载 `V3` 或 `V2`）
- **本地双版本联调**：`scripts/dev-web-version.mjs`

---

## 3. Web-V3 架构分层与依赖方向

```text
packages/web-v3/src/
├── app/         # 应用壳与装配层：bootstrap / entries / router / shell / state / skeleton / services
├── features/    # 业务域层：按领域自治（retrieval / collection / cleaning / masking / index-sets / management / clusters / archive / extraction / client-logs / dashboards / alerts / authorization / grok / data-links / tracing 等）
├── platform/    # 平台基础设施层：http / i18n / persistence / observability / compat / sdk / routing / embedding / request / plugins / ui
└── shared/      # 跨域公共复用层：ui / composables / lib / styles/theme / directives / global / assets / types / utils
```

**分层与依赖约束**：
1. **单向依赖**：`app → features → shared / platform`；`platform` 与 `shared` 不得反向依赖 `features` 业务页面。
2. **传输层解耦**：`platform/http` 只处理认证、空间请求头、请求队列与错误处理，领域服务统一经由 `app/bootstrap/register-services.ts` 注册，传输层不直接依赖业务聚合服务。
3. **代际目录说明**：`features/retrieval/{classic,workbench,workspace}` 表示业务实现代际而非 Vue 版本，运行时均为本包 Vue 3 链路，勿按目录名推断 Vue 版本。
4. **兼容债务管理**：`platform/compat` 集中收敛 Vue/TDesign 历史控件适配；存量跨域耦合记录于 `packages/web-v3/ai-native/boundary-debt.json`，禁止扩大耦合后直接改写基线。
5. **禁止回引基线**：不得引入已退役的 `src-native` 路径，构建与 `ai:check` 均会强制拦截。

---

## 4. 高频命令速查（在 `bklog/web` 根目录执行）

### 开发与构建
```sh
pnpm dev                  # 启动 V3 开发服务（默认端口 4175）
pnpm dev:v2               # 启动 V2 封版服务用于对照（端口 8001）
pnpm dev:web-version      # 本地联调 V2/V3 双版本切换入口
pnpm build                # 执行 V3 + V2 双构建并拼装 static/dist/index.html
pnpm build:v3             # 仅构建 V3（含部署与产物校验）
pnpm build:v2             # 仅构建 V2
pnpm build:apm            # 构建监控 APM 嵌入式日志包
pnpm build:trace          # 构建监控 Trace 嵌入式日志包
```

### AI-Native 快速理解与影响分析
动手修改 V3 模块前，先使用内置 AI-Native 工具获取上下文与反向影响面（详细说明见 `packages/web-v3/ai-native/README.md`）：
```sh
pnpm ai:context --module=retrieval --limit=30           # 获取指定业务域入口、契约与测试索引
pnpm ai:impact features/masking/index.tsx --limit=30    # 反向追踪静态依赖与受影响路由
pnpm ai:index                                           # 刷新依赖图谱与模块描述
pnpm ai:check                                           # 校验源码完整性、分层边界、路由签名与图谱一致性
```

### 测试与质量门禁
```sh
pnpm test                    # 编译 Paraglide i18n 并运行 packages/web-v3/tests/*.test.mjs
pnpm typecheck               # vue-tsc 类型检查
pnpm typecheck:regression    # 按 typecheck-status.json 做类型回归门禁校验
pnpm check:design-tokens:diff # 增量校验改动中的遗留 MagicBox hex、字族、字重与圆角规范
pnpm check:design-tokens     # 只读盘点 src/features 存量设计规范债务
pnpm check:theme             # 校验主题样式覆盖率与 TDesign 样式漂移
pnpm verify                  # 完整验证：native-state + boundaries + theme + ai:check + test + build
```

---

## 5. 基础开发与代码规范

1. **技术栈边界**：
   - `packages/web-v3` 新代码使用 Vue 3 + TypeScript/TSX 或 SFC + Pinia + TDesign Vue Next，**禁止**新引入 `bk-magic-vue` 或 `vuex`。
   - 从 `upstream/master` 同步 `bklog/web`（V2）修复时，除合入 `packages/web-v2` 外，需核对并在 `packages/web-v3` 对应模块完成等效移植。
2. **主题与样式（设计系统标准）**：
   - 机器可读 Token 标准为 `packages/web-v3/ai-native/design-tokens-standard.json`，组件规范为 `packages/web-v3/ai-native/theme-design-spec.md`。
   - 业务样式统一使用 `--bk-*` / `--bklog-*` / `--td-*` 变量，禁止新增 MagicBox 遗留硬编码 hex；Chrome/表头/Tab/Popconfirm 强调字重统一 `500`，标准控件圆角 `4px`、面板 `6px`。
   - 不使用未定义 token，不随意以全局样式污染组件库；业务样式改动后必须运行 `pnpm check:design-tokens:diff`，公共主题改动同步运行 `pnpm check:theme`。
2b. **弹出层与 z-index（统一 Overlay 管理）**：
   - 源码出口 `packages/web-v3/src/shared/global/overlay/`，CSS 兜底 `packages/web-v3/src/shared/styles/theme/overlay.scss`。
   - Dialog / Drawer / Popup / Tippy / Message 禁止业务写死高层静态 `z-index`（如 `9999` / `99999`）；层号只从 `__bk_zIndex_manager` / `overlayRegistry` / `useOverlayZIndex` 分配。
   - 打开模态前应收起同锚点 tippy/下拉；第三方控件写死层号时优先扩 watcher + theme 变量兜底，禁止再用更大魔法数覆盖。
3. **国际化（i18n）**：
   - 用户可见文案统一走 `@/platform/i18n`（Paraglide + 历史 key 兼容层），禁止硬编码裸中文文案；增改文案后运行 `pnpm i18n:compile` 校验。
4. **命名与代码质量**：
   - 文件/目录使用 `kebab-case`，组件名使用 `PascalCase`。
   - 遵循仓库 Prettier / ESLint / Stylelint 与 `simple-git-hooks`（`pre-commit`、`commit-msg`），**禁止**使用 `--no-verify` 绕过钩子。
   - 新增源码与配置文件需带标准 MIT License 头（`.md` 文档除外）；提交前清理调试用 `console.log` 与 `debugger`。
5. **验证结论实事求是**：
   - 静态分析、单测、类型检查与浏览器验证分开表述；未实际执行的命令或页面验收不得宣称通过。

---

## 6. 数据保护红线、本地环境与 E2E 边界

1. **禁止写入和提交的内容（私有仓库同样适用）**：
   - **Mock 与抓包数据**：严禁将任何本地录制的 Mock 数据、接口抓包响应、Mock 场景目录（如 `**/architecture-chema/mock/**`、本地 E2E Mock JSON、HAR 文件、浏览器快照、网络录制导出等）写入仓库或提交到 Git / GitHub。
   - **线上与真实业务数据**：严禁提交任何生产或测试环境导出数据、真实业务/空间/索引/资源标识与名称、日志正文、查询条件、接口请求/响应或真实用户账号信息。
   - **敏感凭据与业务截图**：严禁写入或提交密码、密钥、Token、Cookie、认证头、会话信息、`.cookie`、`.env.local` 或真实业务页面截图/录屏/视觉基线图；禁止通过部分脱敏、编码、Base64 或 `git add -f` 绕过。
2. **本地验证与合成数据**：
   - 本地开发仅从已忽略的 `.env.local`（复制自 `.env.example`）和 `.cookie` 读取配置与会话，禁止在对话、代码或提交信息中回显凭据原文。
   - 仓库内单元测试仅允许从零构造极简合成数据；提交、推送或创建 PR 前必须检查待提交差异、暂存区与新增文件。
3. **E2E 统一仓库外收口**：
   - 所有 E2E 运行时、Mock 业务数据与测试 Case 统一维护在独立外部仓库 `bklog-e2e`，通过用户级全局 Skills 与本地 gitignored 的 `.aafe.config.json` 绑定执行。
   - 严禁在 `bklog/web` 内写入或提交任何 E2E 运行时代码、Mock 录制数据、YAML/spec 用例、`.aafe.config.json` 或测试报告；MCP 远端同步仅在用户明确指令下执行。

---

## 7. 延伸文档索引

- V3 源码结构说明：`packages/web-v3/src/README.md`
- AI-Native 索引与门禁：`packages/web-v3/ai-native/README.md`
- V3 设计系统 Token SSOT：`packages/web-v3/ai-native/design-tokens-standard.json`
- V3 组件主题规范：`packages/web-v3/ai-native/theme-design-spec.md`
- 本地开发与 GPG 提交环境配置：`README.md`
- 仓库级数据保护红线：`../../AGENTS.md`
- 独立外部 E2E 工具与规范：用户级全局 Skill `bklog-e2e`（通过本机 gitignored `.aafe.config.json` 绑定仓库外 `dataRoot`）
