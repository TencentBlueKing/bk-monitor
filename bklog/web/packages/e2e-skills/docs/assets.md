# 原有业务资产与运行入口

本目录是提取后补齐的交付说明，原始业务资料保留在 `../assets/architecture-chema/README.md`。历史文档中的操作指令仅作为来源记录；不因读取快照而执行提交、上传或修改全局配置。

## 来源与关系

原 `.aafe/docs/architecture-chema` 保存在 `assets/architecture-chema`：文档、JSON 清单、Mermaid、人工用例、YAML、验证方案、fixtures、工具脚本及 Mock JSON 均在。`tests` 下保留 894 份 spec（863 全量 + 31 Mock 子集）；仅去掉历史报告与运行时配置。

原 `.aafe/e2e/specs` 的 48 份 spec 保存在 `assets/e2e/specs`，其 `tests/ui-ai/cases` 来源目录的 48 份 YAML 同时保存在 `assets/e2e/cases`。两批来源分别记录，不能只因为同名就声称是当前 YAML 的最新编译结果。原 `space-load-recovery.spec.js` 含 9 个 skipped unsupported，保留原貌并在检查报告中列出，不能据此判定功能通过。

## 独立复跑入口

在模块根目录运行：

```sh
npm run check:assets
node bin/cli.mjs validate templates/legacy-retrieve.config.json
node bin/cli.mjs validate templates/legacy-manage.config.json
```

启动隔离的 BKLog 本地 E2E 服务、确认 hosts 后，选择本次相关用例，在配置 cases 数组中引用 `assets/architecture-chema/cases/*.yaml`，然后：

```sh
node bin/cli.mjs run templates/legacy-retrieve.config.json
```

上述模板采用历史录制场景的空间/索引，仅用于本地 Mock。`entryOverride` 显式指定本次本地路由；在线仍只能使用 TAPD 目标配置，不继承历史 ID。Mock `legacyMock` 读取场景 manifest 的响应记录，不读取 HAR/截图。相同请求多份冲突响应、缺失文件、未匹配 API 都失败，不用空成功补齐。

863 份 architecture YAML 都能被兼容器解析；在另外 48 份变更 YAML 中，6 份可解析，42 份包含当前适配器尚不支持的语义，执行前明确拒绝。解析成功只意味着可交给运行器，不意味着环境/选择器有效或产品行为通过。原始 specs 全量保留，仍可在原项目工具链排障，但本模块不直接执行其硬编码地址、旧 fixture 和跳过断言的逻辑。模块统一从 YAML 通过认证/Mock fixture 执行，以避免绕开环境与凭据约束。

原工具脚本也作为快照保留；其中依赖 AAFE 编译器、仓库源码或原目录布局的脚本不宣称脱离产品仓可直接运行。当前独立入口为本包 CLI、legacy adapter 与资产检查脚本。后续要改业务步骤，应先改来源 YAML，再评审生成物，不能静默执行被旧编译器跳过的步骤。

## 重复提取和完整性

```sh
python3 scripts/sync-assets.py --web-root /absolute/path/to/bklog/web --output /new/path/assets
```

相同输出可重复执行；已存在且内容不同会拒绝覆盖，需输出到新目录做差异审阅。manifest 记录每一项原文件和输出文件的 hash；非 JSON 源码/资料保持原文，JSON 检查常见凭据字段并按需脱敏。当前快照未命中凭据字段。49 个排除项逐条保留理由，包括 HAR/截图、运行报告/配置和 `.DS_Store`。认证目录不在导入范围。

历史录制响应含真实业务结构和历史环境标识，这个包是项目内部自测资产；分发到其他项目之前需复核数据适用性，不能把历史数据视为通用合成数据。
