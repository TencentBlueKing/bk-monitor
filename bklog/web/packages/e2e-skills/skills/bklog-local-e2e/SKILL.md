---
name: bklog-local-e2e
description: 本地 E2E、API Response Mock、Playwright YAML 用例设计和运行时使用；不要求 Token，不把合成测试当作在线测试。
---

# bklog-local-e2e

阅读 [Local Mock](../../docs/local-mock.md) 和 [YAML](../../docs/yaml.md)。

任务启动后快速启用私有 e2e 数据：

1. 确认 `.aafe.config.json` → `e2e.localMock.dataRoot` 为仓库外绝对路径。
2. 用 MCP `get_repository_directory`（`projectId=bk_log_web`，`directory=bk_log_web/GLOBAL_SMOKE`）拉 GLOBAL_SMOKE；快照写入仓库外临时文件。
3. `npm run e2e:sync-smoke -- --snapshot=<快照文件>`。
4. 确认 `dataRoot/architecture-chema/{cases,mock}` 已就绪（YAML + mock 场景）。
5. `npm run e2e:doctor` → `npm run e2e:mock`。

用隔离本地服务和明确 baseURL。按实际接口建立合成响应；未覆盖 API 必须失败。templates/examples 仅作合成验收。相对路径以 Skill 目录解析。
