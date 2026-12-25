# 小鲸公共接口与 Hermes 执行适配

监控小鲸通过 `AI_AGENT_BACKEND=hermes` 在主进程中调用 Hermes SDK。AIDEV 继续管理智能体配置、会话、指令切换、知识库和工具授权。公共仓库只包含适配代码，获授权的内部镜像单独安装 SDK 与观测包。

```mermaid
flowchart LR
    Request[当前用户请求] --> Platform[AIDEV 配置与会话]
    Platform --> Tools[按请求装配授权工具]
    Tools -->|标准告警诊断| Direct[读取已有分析与监控证据]
    Tools -->|其他问题| Hermes[Hermes SDK]
    Direct --> SSE
    Direct --> Trace
    Hermes --> SSE[流式响应]
    SSE --> Caller[现有前端更新已创建的 AI 消息]
    Caller --> Platform
    Hermes --> Trace[宿主 OpenTelemetry Provider]
```

AG-UI 会话启用卡片时，完整匹配「帮我分析告警ID为{数字ID}的告警事件」或「帮我分析一下告警ID为{数字ID}的告警事件」的请求直接调用已挂载的 `publish_alert_diagnosis`。详情面板追问也可按完整模板直接读取。每次都复核当前用户、空间权限和告警归属，沿用会话写入和卡片绑定流程。场景切换、选区上下文及带额外要求的问题走模型。标准诊断不调用模型，Trace 用 `bk.alert_analysis.answer_kind` 区分回答依据。

已认证用户查询真实告警的完整报告或结论时，`get_alert_analysis_result` 携带 `include_incident=true` 和 `include_incident_context=true`，优先使用独立分析。旧网关返回 HTTP 400 时移除这两个参数重试一次。指定分析任务、联调和其他单项查询不请求故障数据。关联内容的首次展示、回放和卡片追问均需当前业务的告警及故障查看权限。

- 复用故障分析（`source.type=incident_analysis`、`reuse_incident=true`、`mode=1`）时，结论适用于整个故障。完整报告按结论、维度、Trace、日志、事件的顺序展示该版本已返回的面板，最多五张卡。仅查结论时只展示故障结论卡。上游负责按告警成员过滤面板，监控不扩查其他成员。
- 故障结论卡以纯文本展示结论、根因和处理建议。摘要包含可识别的报告小节时，只保留开头的核心结论。Trace 和日志面板标记为 `evidence_scope=incident` 时，卡片摘要会注明证据由关联故障共享，不能据此认定证据仅属于当前告警。
- Trace 和日志面板分别要求唯一的应用和索引集，并通过 `search_spans` 或 `search_logs` 的资源鉴权。缺失或范围不明的面板记入 `missing_panels`，鉴权失败记入 `panel_errors`，保留其他可展示卡片。若因权限问题没有可展示卡片，返回相应错误，不补查原始数据。
- 关联摘要（`status=incident_context`）只在关联卡片内展示故障编号、纯文本摘要及最多三条证据。这些线索仅供排查当前告警，不能据此认定单条告警的根因。

未查到已有结果时，先保留已确认的告警时间线，再按权限补查原图。对能确定服务、告警时段和唯一索引的已结束 APM 服务告警，还可按下文的日志与 Trace 核对规则补充样本统计。首答不请求日志正文，不展示具体 Trace ID。补查共用两秒预算，最迟到首答开始后四秒停止等待补查，不延长上游报告查询的超时。任务运行中只补查指标，分析服务故障时不扩大查询。上述路径均不创建分析任务。

「查看告警 {数字ID} 的指标趋势」会先读取已授权的告警详情。仅对已结束、可还原原图的单指标自定义时序，按 `execute_range_query` 的权限与查询范围校验后，通过告警详情页的 `alert_graph_query` 读取原图，跳过不展示的关联 Trace。查询配置由服务端按已授权的告警 ID 重建，不接收客户端的表达式或筛选条件。只保留当前曲线在告警开始（含）到结束（不含）之间的采样点，按时间去重，分别标注峰值、最后有效点和最近一次告警事件对应的采样值。该路径标记为 `direct_alert_trend`。复杂表达式走常规分析，缺测值不补零，无有效点、数据冲突或响应被截断时不推断峰值。监控时序表不转为 BkBase SQL 查询。

当原图只有一条当前曲线且带有唯一静态阈值线时，趋势回答直接给出峰值与阈值的差，以及采样点相对阈值的分布。仅按原图采样周期统计连续点，缺测和时间跳跃会分段。采样点数量不代表触发次数或持续时长。历史追问「告警 {数字ID} 的峰值和触发阈值相差多少？」会重新校验并读取数据，不重复发图，Trace 标记为 `direct_alert_threshold`。

「查看告警 {数字ID} 的时间线」使用本轮授权的 `get_alert_info`，校验业务和告警 ID，按北京时间分别列出异常、创建、最近一次事件和结束时间。只按已恢复状态解释恢复时间，已失效、未恢复、缺少结束时间均不推断恢复。Trace 标记为 `direct_alert_timeline`。

主站在主回答完成后请求 `prompt_suggestion/`。后端用当前会话已保存的问答摘要、卡片类型、近期同一告警的问题和可查方向单独调用一次不挂工具的模型，返回 0 至 3 条自然语言问题。生成追问会消耗模型 Token，不延迟首答。无可查方向、模型超时、输出无效或无法核对告警时返回空列表。供直接消费流事件的客户端使用的 `monitor.report_suggestions` 保留带编号的兼容问法。

短问只承接最近一轮确认的告警。固定短问优先直接查询，交给模型时仍限定同一目标。自由问法还需完整匹配该轮推荐指纹。历史绑定有效期 15 分钟，推荐缓存 10 分钟，每次执行都重新鉴权。

告警追问交给模型后，发布实时结论卡和继续推荐都要求本轮最近一次详情查询成功，并核对业务、告警和详情完整性。服务端自动关联该详情的证据引用。推荐时过滤同一告警已问过的方向，模型返回后再核对最新问答，丢弃会话切换后的过期推荐。

「告警 {数字ID} 期间有哪些异常日志？」查询已结束且跨度不超过 24 小时的 APM 服务告警，Trace 标记为 `direct_alert_logs`。本轮分别校验告警详情、关联索引、字段和日志查询权限。服务名须与告警维度一致，只对同业务下唯一、无附加条件的普通关联索引应用服务名和 ERROR、FATAL 精确过滤。逐条核对最多 100 条样本的服务、级别和时间（含开始，不含结束）。同一 Trace 最多展示一条，最多展示 5 条。上游未确认完成时，只说明已返回的样本情况，不据此断言没有异常。

「告警 {数字ID} 的错误日志能和 Trace 对上吗？」仅在上轮日志样本含有效 Trace ID 时推荐。每次按本轮授权重查错误日志，只请求时间、服务、级别和 Trace ID，再通过 `get_alert_traces` 一次读取告警关联样本。校验应用、服务及查询时间后，只核对在告警时段内开始的链路，分别统计匹配 ID 数、对应日志条数和标记错误的链路数。关联样本非全量，未匹配不能排除关联。Trace 标记为 `direct_alert_log_traces`。

日志卡片按查询结果保留命中总数，`sample_count` 默认取 5 条，允许 1–50 条。界面先展示 3 条样本，其余按需展开。仅查询关键词时应说明匹配范围，不能据此推断精确的服务或日志级别计数。

同一份诊断报告的卡片先逐张校验、去重，再批量登记。平台确认保存回答后，按会话、用户、业务和轮次统一绑定，顺序以登记时为准。数据库部分匹配时整组回滚。在强制持久化模式下，数据库登记或绑定失败会中止展示。已完成数据库绑定但缓存仍是待绑定状态时，历史回放会重新读取数据库。

## 引用与执行

```bash
# 监控引用ai_agent: 在项目根目录下
ln -s "$(pwd)/ai_agent" bkmonitor/ai_agent

# 日志引用ai_agent: 在项目根目录下
ln -s "$(pwd)/ai_agent" bklog/ai_agent
```

监控 Docker 镜像已显式复制 `ai_agent/`，无需另建软链接。公共默认配置沿用 `aidev`，内部 Values 显式设置 `AI_AGENT_BACKEND=hermes`。选择 Hermes 后，缺少运行时会报配置错误，不会转到其他执行内核；缺少 SDK 时隐藏该入口。

Hermes 只执行当前智能体挂载的 Python/MCP 工具及知识查询，不启用通用本地编程工具。MCP 认证沿用当前请求的用户身份；包含用户认证头的配置只在该请求内缓存。SDK session 使用用户与平台会话的组合标识，不启用 SDK 会话数据库。

本次恢复主 Agent、MCP 与平台指令映射的显式切换。平台关联子 Agent 的自动委派留作后续接入。

平台历史会恢复用户约束和已保存的工具记录，缺少结果的历史工具调用标记为未确认。会话写入沿用现有调用方职责：前端先创建 AI 消息，再根据流式响应更新它；执行适配层不另建 AI 消息。其他 API 调用方继续通过现有会话内容接口保存结果。工具过程通过 SSE 和 Trace 展示；不承诺把本轮全部工具结果持久化为下一轮历史。

流式响应沿用前端的 `text`、`think`、`done`、`error` 事件及 `[DONE]` 终止标记，空闲时发送 SSE heartbeat。执行失败或截断不发送成功完成事件；会话写入错误由原有内容接口反馈。关闭 HTTP 响应会取消本轮 SDK 调用；已开始的外部工具是否立即停止，仍取决于其 transport 对取消的支持。

## AG-UI 前端接入

升级小鲸组件的环境配置 `AI_AGENT_STREAM_PROTOCOL=agui`，后台将 Hermes 事件转换成 `RUN_*`、`TEXT_MESSAGE_*`、`TOOL_CALL_*`，由 HTTP 层保存正文和结构化工具历史。前端只保存用户消息，不再创建 AI 占位消息。完整接口、保存职责、停止和错误行为见 [AG-UI API 契约](docs/agui-api.md)。

上述调用方保存与旧 SSE 约定只适用于 `legacy` 模式。公共默认保留 `legacy`，升级环境必须与新版前端一起切换协议。

### 智能渲染

开启 `AI_AGENT_BACKEND=hermes` 和 `AI_WHALE_GENERATIVE_UI_ENABLED=true` 后，监控在 Django 启动时将
[`catalog.json`](services/contracts/generative_ui/catalog.json) 和 [`spec.schema.json`](services/contracts/generative_ui/spec.schema.json)
加载为 SDK 组件目录。新增组件时同步更新前端注册和这两份导出文件，并核对契约版本。服务端不会扫描前端源码。

每轮对话独立创建 `GenerativeUITurn`。`lookup_component` 检索组件及属性，`publish_component` 提交展示请求。
指标、告警列表、事件和日志必须引用本轮成功查询返回的 `result_ref`。监控从查询结果提取可展示字段，SDK 校验组件和属性。
通用工具与专用诊断工具共用发布顺序、去重和数量限制。监控保存回答并绑定卡片后才发送渲染内容，回放和追问仍需检查权限。

## 私有运行时镜像

普通镜像默认 `AI_AGENT_HERMES_ENABLED=false`，只执行 `uv sync --locked`，不依赖私有索引、额外构建参数或流水线改造。

需要构建包含 Hermes SDK 的内部镜像时，开启 `AI_AGENT_HERMES_ENABLED=true`，通过标准 `pip.conf`（BuildKit secret）或无凭据 HTTPS 索引地址从获授权的 Python 包源直接安装固定版本：

```bash
# 方式 1：使用内部 pip.conf（推荐，适合需要认证的私有 PyPI；凭据不进 ARG 和镜像层）
docker buildx build --platform linux/amd64 --load -f bkmonitor/Dockerfile \
  --build-arg AI_AGENT_HERMES_ENABLED=true \
  --secret id=python_package_config,src="$PRIVATE_PIP_CONFIG" \
  -t monitor:hermes .

# 方式 2：直接指定无凭据 HTTPS 镜像源（可选挂载 .netrc 认证）
docker buildx build --platform linux/amd64 --load -f bkmonitor/Dockerfile \
  --build-arg AI_AGENT_HERMES_ENABLED=true \
  --build-arg AI_AGENT_PIP_EXTRA_INDEX_URL="https://pypi.example.com/simple/" \
  --secret id=python_package_netrc,src="$NETRC_FILE" \
  -t monitor:hermes .
```

默认安装包版本由 `Dockerfile` 中的 `AI_AGENT_HERMES_PACKAGES` 固定，可按需通过 `--build-arg AI_AGENT_HERMES_PACKAGES=...` 覆盖（支持标准 `pkg==version` 或带 `#sha256=` 的无凭据 HTTPS Wheel 直链）。

如果构建流水线覆盖了上述参数，请同步升级到 `bkai-hermes-core[generative-ui]==0.8.5` 和 `bkai-otel-hermes==1.3.0`。镜像检查会校验 SDK 版本、智能渲染接口与 `hermes_core.whale` 高优会话协议能力（分支会话 Fork、会话文件与多模态上传、`property.docSchema` 技能工具与知识库按轮收敛、多模型双通道路由与思考深度滑块契约、生成中补充指令 `chat_steer/`）。

安装脚本 `bkmonitor/scripts/install_ai_agent_runtime.py` 会从 `bkmonitor/pyproject.toml`（主依赖与 `aidev` 依赖组）自动提取宿主已安装版本作为 `-c` 约束文件，配合 `--no-binary=pillow` 与 `--upgrade-strategy=only-if-needed` 执行安装；安装后复核宿主直接依赖零漂移，并运行 `pip check` 与 `check_ai_agent_runtime.py --required`。无需手工维护第二份分平台锁文件，也不与宿主 `uv.lock` 哈希强耦合。

## Helm Values 配置

使用现有 Chart 的 `monitor.image` 和 `monitor.extraEnvVars`，由内部 Values 选择包含 SDK 的镜像。模型凭据放在集群 Secret，通过 `valueFrom.secretKeyRef` 注入；不在 Pod 启动时联网安装包。

`extraEnvVars` 是列表，Helm 合并会替换整个列表。下面仅示意需要追加或更新的条目，不能作为短列表 overlay 直接覆盖环境已有配置：

```yaml
monitor:
  image:
    registry: registry.example.com
    repository: monitoring/monitor
    tag: approved-hermes-runtime
  extraEnvVars:
    - name: ENABLE_AI_ASSISTANT
      value: enabled
    - name: AI_AGENT_BACKEND
      value: hermes
    - name: AI_AGENT_HERMES_LLM_API_KEY
      valueFrom:
        secretKeyRef:
          name: monitor-hermes-model
          key: api-key
    - name: AI_AGENT_HERMES_LLM_BASE_URL
      valueFrom:
        secretKeyRef:
          name: monitor-hermes-model
          key: base-url
    - name: AI_AGENT_HERMES_LLM_MODEL
      value: selected-model
    - name: AI_AGENT_HERMES_LLM_PROVIDER
      value: selected-provider
    - name: AI_AGENT_OTEL_ENABLED
      value: "true"
```

| 配置 | 默认值与作用 |
| --- | --- |
| `AI_AGENT_HERMES_HOME` | `/tmp/bkmonitor-hermes`，必须可写；只写固定身份与受控配置 |
| `AI_AGENT_HERMES_MAX_ITERATIONS` | `15`，限制模型/工具循环 |
| `AI_AGENT_STREAM_HEARTBEAT_INTERVAL_SECONDS` | `10`，流式空闲心跳间隔 |
| `AI_AGENT_HERMES_LLM_API_KEY/BASE_URL/MODEL/PROVIDER` | 配齐后默认走指定 OpenAI 兼容直连端点；密钥及地址通过 Secret 注入 |
| `AI_AGENT_HERMES_LLM_DIRECT_MODELS` | 可选逗号分隔直连模型列表；显式切换至非直连授权模型且配置了模型网关时自动路由至 AIDEV 模型网关 |
| `AI_AGENT_HERMES_ACCESS_TOKEN` | 未配置直连密钥时，沿用 AIDEV 模型网关及应用认证，可选补充网关 access token |
| `AI_AGENT_OTEL_ENABLED` | `false`；启用时复用监控已经初始化的 TracerProvider 与 exporter |
| `AI_AGENT_OTEL_CAPTURE_CONTENT` | `false`，正文采集总开关 |
| `BKAI_OTEL_HERMES_CAPTURE_MESSAGES` | 可单独设为 `true`，在 Agent 和模型 Span 记录 `gen_ai.input.messages`、`gen_ai.output.messages`。模型输入可能包含历史对话和工具返回的上下文 |
| `BKAI_OTEL_HERMES_CAPTURE_SYSTEM_INSTRUCTIONS` | 单独控制模型请求的独立系统指令。随消息发送的 system 角色仍由消息采集控制，APM 详情会提取、去重 |
| `BKAI_OTEL_HERMES_CAPTURE_TOOL_DEFINITIONS` | 采集工具名称、描述和参数 Schema。模型请求记录提供给模型的工具列表，直达查询仅记录本次执行且有定义的工具 |
| `BKAI_OTEL_HERMES_CAPTURE_TOOL_CONTENT` | 模型工具参数和返回值可能包含业务数据。直达工具仅保留参数结构、请求的面板类型和结果摘要 |
| `BKAI_OTEL_HERMES_MAX_CONTENT_LENGTH` | 消息内容长度上限，可设为 `8192`。SDK 会脱敏并对超长内容生成截断摘要 |

只排查输入输出时，保持总开关关闭，单独启用消息采集。配置对生效后产生的新 Trace 有效。

### 如何核对告警分析的执行线

- 固定问法直接查报告时，`invoke_agent` 下有 `execute_tool publish_alert_diagnosis`。缺报告且允许补查时，按实际执行情况追加告警详情和原图查询。通过 `gen_ai.tool.call.id` 可核对 AG-UI 事件。此路径没有模型请求、系统提示词或 Token 用量。
- 普通对话由 Hermes 上报 `chat` 和 `execute_tool`。在模型节点查看实际模型、服务端返回的用量及按策略采集的输入和工具列表。统计只累计模型节点，不重复计算 Agent 汇总值。
- `bk.turn.route`、`bk.alert_analysis.answer_kind` 和 `bk.alert_analysis.supplement` 分别说明取数路径、首答依据和补查结果。工具的 `error.type` 标识失败类型。即使降级回答成功，也能区分上游故障和缺少报告。

不在适配层新建第二个 Provider 或复制其他应用的上报 Token。Trace 沿用宿主 HTTP/Celery 上下文，SDK 与观测插件产生 Agent、模型和工具 Span；会话内容仍通过原有平台接口保存。

## 验证

```bash
# 从仓库根；测试不访问 AIDEV、业务数据或真实模型。
bkmonitor/.venv/bin/python -m pytest -c /dev/null --rootdir=. ai_agent/tests -q

# 从 bkmonitor/；内部镜像或环境必须通过 required 检查。
.venv/bin/python scripts/check_ai_agent_runtime.py --required
```

不含私有 SDK 的公共开发环境会跳过实际 SDK 用例；内部运行时验收必须确认这些用例没有跳过。测试使用固定 HTTP 模型响应，覆盖真实 SDK 的同步/异步工具、流式/非流式和 Trace 关联，不能据此宣称真实模型效果或业务试点通过。上线前还需完成内部镜像构建、Chart 渲染、用户权限正反例、页面会话与真实工具验收。
