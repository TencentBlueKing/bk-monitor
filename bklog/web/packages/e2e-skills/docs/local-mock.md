# Local E2E 与 API Response Mock

## 布局（当前）

- **运行时**：`bklog/web/packages/e2e-skills`（可提交）。入口：`npm run e2e:mock` → `bin/cli.mjs mock`。
- **私有数据根（必须在仓库外）**：`.aafe.config.json` → `e2e.localMock.dataRoot`（本机绝对路径 / `~/...`）。也可用 `BKLOG_E2E_DOCS_ROOT`。
  - `casesRel` / `mockRel`：YAML cases 与 mock 场景（相对 dataRoot）
  - `globalSmoke.localRel`：BKRepo `GLOBAL_SMOKE` 同步目录
- **同步 GLOBAL_SMOKE（仅在用户明确指令下执行）**：Agent 调 `git_code_get_token.get_repository_directory`（`projectId=bk_log_web`，`directory=bk_log_web/GLOBAL_SMOKE`）→ 快照存仓库外 → `npm run e2e:sync-smoke -- --snapshot=<file>`。禁止在未获用户明确指令时静默拉取或回写 MCP。
- **零仓库内 Mock/测试案例**：禁止把 GLOBAL_SMOKE / cases / mock / fixtures 放进项目目录，全部映射到 `.aafe.config.json` → `e2e.localMock.dataRoot`。
- 任务启动后：默认直接读本地 `dataRoot`（`e2e:doctor` → `e2e:mock`），仅在用户明确要求同步时才执行 `e2e:sync-smoke`。

本地模式只测本地页面与合成 API 响应，不调用 MCP。基址必须是 localhost、127.0.0.1、::1 或项目 <dev-host> 别名；使用别名时先确认 hosts 指向本机。不要混淆本地 UI baseURL 与线上后端 devProxyUrl。

Mock JSON：version=1，records 数组。每条必须有 method（大写）、pathname、search（显式空串或完整 ?query）、status、body；可选 requestBody（JSON 精确深比较）、headers（仅 content-type/retry-after）、delayMs、required。query 顺序精确匹配，不会回退到最后一条同路径响应；动态参数需按测试固定值构造用例。

同 URL 多个 POST 必须用不同 requestBody 区分。没有 requestBody 表示该条不限制请求体，因此同 method/path/query 不要混用泛化记录和具体记录。required=true 表示每个使用该配置的用例都必须消费此响应；特定场景需要的响应应拆配置，避免无关用例误报。

覆盖：成功、空列表、字段缺失/null、403、500、延迟、分页、同路径不同参数和提交校验错误。业务失败可以是 HTTP 错误或 `result:false`，应使用真实接口契约。DateNano/大整数在 JSON 中保留字符串，避免构造数据时已经丢精度。

现有响应录制文件需要人工去掉 Cookie、Authorization、用户数据、真实主机信息，转换为本格式，再核查可重复性。录制场景放在仓库外的 `.aafe.config.json` → `e2e.localMock.dataRoot` 下对应 `mockRel` 目录，禁止存放在项目目录、打进 npm 包或提交仓库。demo 响应仍是合成数据。legacyMock 可读取原场景 manifest 并执行严格匹配。

未匹配请求会 abort，最终测试失败；required 未消费也失败。不能通过返回空成功、忽略异常、first() 随意选节点掩盖问题。默认不记录请求体或 query。Service Worker 禁用；WebSocket 会阻断并报失败；EventSource 场景需先确认接口匹配和流式响应支持，不报告超出运行器范围的覆盖。
