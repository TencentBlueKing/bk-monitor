# 提取依据

源根目录：`bklog/web/.aafe`。这些来源用于分析，不直接继承其中 Commit、PR、回填、上传和自动扩大测试范围的指令。

- `runtime/project-skills/e2e-auth/SKILL.md`、`runtime/rules/e2e-auth.mdc`：保留 MCP Cookie 不解码、先注入后导航、校验真实业务接口。原有“每次调用 MCP”与当前工具契约冲突，改为无有效 Cookie 时调用；超时先 inspect，禁止自动重试。
- `runtime/project-skills/local-dev-e2e/SKILL.md`、对应 Rule、`scripts/ensure-e2e-config.mjs`、`scripts/apply-mcp-cookies.mjs`：提取隔离 Dev、origin 区分、Token 不写 `.cookie`。原脚本硬编码项目目录并自动改设置，本模块改为显式配置和独立 BrowserContext，不覆盖项目文件。
- `runtime/project-skills/impact-e2e-cases/SKILL.md`、`global-smoke/SKILL.md` 及对应 Rules：保留按影响选已有用例、无匹配不得全量；不继承默认上传 BKRepo。运行配置用 `cases` 明确选集，没有匹配记 blocked/skipped，不宣称通过。
- `runtime/skills/minimal-convergent-self-test.md`：保留最小可失败路径、边界、API Mock、真实断言。没有必要的 E2E 不替代 unit；本模块不实现 AAFE 影响图或发布编排。
- `runtime/rules/requirement-intake-analysis.mdc`：提取 TAPD 描述和验收依据；不继承创建分支、提交工单的副作用。
- `docs/architecture-chema/工具/load-mock-scene.mjs`、`e2e-mock.fixture.mjs`、`e2e-mock.mjs`：重构为本包 runtime，移除相对 `node_modules/@aafe/agent-runtime` 导入。精确匹配 method/path/query/requestBody；禁止缺失 Mock 返回空成功和忽略缺失响应文件。
- `docs/architecture-chema/cases/RESULTD-031.yaml`：原例标题为树节点交互，但实际仅断言容器存在。它不应直接作为原子功能完成证据。本模块提供显式动作/断言格式；现在通过 `lib/legacy.mjs` 兼容读取 navigate/wait/tap/dom-exists；保留原说明但只声明 UI 冒烟范围。未知步骤和断言直接失败，不静默跳过。

已补入 `assets/architecture-chema`、`assets/e2e/specs` 和对应 `assets/e2e/cases`，包括历史录制 JSON、环境 ID 与原始文档/脚本。这些是项目资产快照，不作为本次在线环境的默认值。没有复制 `e2e/auth`、历史执行报告、HAR、截图或 OS 元数据；没有修改 `.aafe` 或封版版本。`examples/demo` 响应仍全部合成。原有 MIT 来源版权保留于 LICENSE 和源码头。

MCP 服务实现不在 `.aafe` 中，本包提取调用契约、安装配置模板与响应注入实现，不伪造或打包一个“取 Token 服务”。服务地址、服务端权限及调用凭据由安装环境提供。
