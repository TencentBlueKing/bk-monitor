# Python 依赖安全扫描报告

- 扫描日期：2026-12-22
- 代码版本：`5fcf1411bb`
- 漏洞数据：[OSV](https://osv.dev) 的 PyPI 记录。同一 CVE 的 GHSA 与 PYSEC 已合并。严重程度采用 GitHub Advisory 已审定的定性等级；没有已审定等级时，依次使用 CVSS v3、v4。两者都没有时记为未定级，不并进严重、高、中、低的计数
- 结论范围：锁定或钉死的版本、公告等级、生产环境会不会装上、业务代码有没有直接引用

本报告只记录公开公告的编号、影响面和修复版本，不包含利用步骤。

## 扫描范围

仓库里有三套 Python 依赖，生产安装方式不同。

| 组件 | 清单 | 生产环境如何安装 | 本次纳入生产闭包 |
| --- | --- | --- | --- |
| 监控 `bkmonitor` | `bkmonitor/uv.lock`（解析出 299 条记录，含虚拟项目和路径包 `bk-monitor-base`） | 镜像 `bkmonitor/Dockerfile` 执行 `uv sync --locked --no-install-project --no-dev`。`--no-dev` 只排除名为 `dev` 的组；`test` / `stubs` 不在默认组里。`aidev` 写在 `default-groups` 里，会装进镜像 | 263 个 |
| 基础库 `bk-monitor-base` | `bk-monitor-base/uv.lock`（151 个可安装包，另有 1 条本项目记录） | 作为监控的路径依赖时只带运行时依赖。单独锁定的版本和监控镜像不完全相同 | 97 个运行时包 |
| 日志 `bklog` | `bklog/requirements.txt`（84 个 `==` 钉死的直接依赖） | 安装该文件，不安装 `requirements_dev.txt` | 84 个直接依赖 |

监控镜像以 `bkmonitor/uv.lock` 为准。基础库锁文件里的 Django、cryptography、certifi 版本更高，不能当成监控镜像已经升到这些版本。

日志没有锁文件，传递依赖没有钉死，本次只覆盖 `requirements.txt` 里写明版本的直接依赖。`requirements_dev.txt` 里的 9 个钉死版本只计入开发依赖。

按 Linux x86_64、CPython 3.11.3 解释依赖标记后，去重向 OSV 查询了 **432** 个发行版。只在 Windows 上安装，或只在 3.11.2 及更早解释器上安装的条件依赖没有计入。本地路径包 `bk-monitor-base` 也没有拿去查询。63 个发行版至少有一条未撤回公告，369 个没有匹配记录。查询没有失败。

`bkmonitor/support-files/bkai/package/skills/bk-monitor-data-fetcher/requirements.txt` 只给 `requests` 和 `PyYAML` 写了范围，没有钉版本，也不在上面三个生产安装命令里，本次没有单独查询。

生产闭包（监控镜像、基础库运行时、日志直接依赖）里有 **55** 个受影响发行版，其中 7 个在已定级公告里的最高等级是严重。只出现在开发或测试依赖里的受影响发行版有 8 个。

同一 CVE 只计一次时，已定级的生产公告是 **268** 条：严重 10、高 121、中 99、低 38。上次单列的 3 条 orjson 未定级公告，这次已经有已审核 GHSA，并入上述计数。命中的包版本数量是监控 37/263、基础库 13/97、日志 12/84。

使用情况按下面三类判断：

- **直接引用**：非测试代码里出现 `import` / `from`，包括函数内部导入。`bklog/ai_agent` 是指向仓库根 `ai_agent` 的符号链接，按同一份代码计。
- **间接使用**：生产闭包会安装，业务代码没有直接导入，但请求、加密、证书校验、Markdown 渲染或消息客户端会加载它。
- **未进生产**：只出现在开发、测试或 `requirements_dev.txt`。

## 与上次扫描的差异

上次扫描是 2026-12-21，代码 `d97880f382`。本次 `origin/master` 是 `5fcf1411bb`，中间有 14 个提交。`bkmonitor/uv.lock`、`bk-monitor-base/uv.lock`、`bklog/requirements.txt` 和 `bklog/requirements_dev.txt` 相对上次的 diff 为空。监控镜像仍执行 `uv sync --locked --no-install-project --no-dev`，`aidev` 仍写在 `default-groups` 里，会装进镜像。监控生产闭包仍是 **263**，全部组仍是 **293**。基础库运行时仍是 **97**（标记排除后注册表包 148）。日志直接 pin 仍是 **84**，其中 `blueapps[opentelemetry]==4.16rc9` 和 `bk-crypto-python-sdk[gm]==4.1.1` 带 extras，版本分别与监控锁里的 blueapps、加密 SDK 相同。blueapps 仍是 **4.16rc9**，promql-parser 仍是 **0.12.0**，ijson 仍是 **3.6.0**。这三个版本都没有未撤回的 OSV 记录。监控锁的 tiktoken 仍是 **0.9.0**，日志钉的仍是 **0.11.0**，同样没有未撤回公告。监控镜像里的 orjson 仍是 **3.10.18**。

OSV 按同一规则重新核对了这 432 个发行版（Linux x86_64、CPython 3.11.3；不同版本字符串仍是 331 个）。实时 `/v1/querybatch` 返回的结果里，有公告的发行版是 63 个，没有公告的是 369 个。查询没有失败。本地范围匹配与实时 querybatch 的 432 个结果一致。实时返回的 `modified` 只到微秒，全量包里是纳秒；对齐到微秒后，没有比本次全量包更新的记录，也没有返回全量包里不存在的编号。按已审核 GHSA 的范围排除后，不计入的 7 条仍是：cryptography 44.0.2 上的 PYSEC-2026-3554，mistune 0.8.4 与 3.0.2 上的 PYSEC-2026-2208 / PYSEC-2026-2209，以及 virtualenv 20.30.0 与 21.2.0 上的 PYSEC-2026-4372。这次抽查里，实时查询仍然带回这几条，15.2 的查询本身没有带回 PYSEC-2026-4372。其余同时返回的 PYSEC 都是已经计入的 GHSA 别名。

PyPI 全量包的生成时间是 2026-12-22 01:03:43 GMT，大小 38,948,040 字节，27,407 个文件。上次全量包是 2026-12-20 21:48:24 GMT，38,895,983 字节，27,380 个文件。`modified` 晚于上次全量包的记录有 41 条。文件数增加 27 个，所以这 41 条里有 14 条是就地更新。已定级生产公告从 **262** 条变为 **268** 条：严重 10、高 121、中 99、低 38。上次单列的 3 条 orjson 未定级公告这次并入已定级计数。Django 的 [GHSA-8rmj-xgq5-w9qm](https://github.com/advisories/GHSA-8rmj-xgq5-w9qm) 这次没有再改。日志 **4.2.22**、监控 **4.2.27**、基础库 **4.2.29** 的实时查询仍然没有返回这个编号。详情见优先处理第 1 节。

这 41 条里，打到这 432 个发行版名称的有 9 条，没有打到 uv：

- orjson 的 4 条已审核 GHSA 进入全量包，分别对应上次只有 PYSEC 的 4 条记录。打到监控 **3.10.18** 的 3 条现在有等级：[GHSA-x24x-6cph-g679](https://github.com/advisories/GHSA-x24x-6cph-g679)（CVE-2026-120506）为严重，[GHSA-8w9h-qcf8-jg86](https://github.com/advisories/GHSA-8w9h-qcf8-jg86)（CVE-2026-111182）为高，[GHSA-xx49-6mph-j9xm](https://github.com/advisories/GHSA-xx49-6mph-j9xm)（CVE-2026-111189）为中。范围仍写到 `last_affected` **3.13.0**，没有 `fixed` 事件。公告写明上游 3.13.0 仍未修复。[GHSA-gxwc-9pfr-x84p](https://github.com/advisories/GHSA-gxwc-9pfr-x84p)（CVE-2026-111186）为高，只覆盖 3.12.0 和 3.13.0，当前锁定版本不计入。详情见优先处理第 8 节。
- Pillow 新增中危 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)（CVE-2026-137940）。范围从 0 起，`last_affected` 为 **13.0.0**，没有 `fixed` 事件。监控和基础库锁定的 **11.2.1** 落入。实时查询对当前最新的 **13.0.0** 仍返回这一条。撤回的重复公告 [GHSA-fmhg-jj2c-g77v](https://github.com/advisories/GHSA-fmhg-jj2c-g77v) 不计入。详情见优先处理第 3 节。
- 监控锁里的 docutils **0.20.1** 首次命中公告。它由 `apigw-manager==4.2.4` 带入，进入监控生产闭包。[GHSA-c3cf-rq9c-2hg9](https://github.com/advisories/GHSA-c3cf-rq9c-2hg9)（CVE-2026-144963）为高，[GHSA-v94f-35v7-v735](https://github.com/advisories/GHSA-v94f-35v7-v735)（CVE-2026-144966）为中，修复版本都是 **0.23.1**。业务代码没有导入 `docutils`。详情见优先处理第 9 节。
- ujson 上出现已撤回的重复公告 [GHSA-2rgv-xv42-4wpf](https://github.com/advisories/GHSA-2rgv-xv42-4wpf)，不计入。对应的有效公告是 [GHSA-8g3h-c45c-7pg3](https://github.com/advisories/GHSA-8g3h-c45c-7pg3)（CVE-2026-145573），低，发行版名称写成 **ultrajson**，范围从 4.2.0 修到 **6.0.0**。对 `ujson==5.7.0` 和 `ujson==5.9.0` 的实时查询没有返回这一条，因此不并进当前 ujson 计数。PyPI 上当前的 ujson 发行版是 **6.1.0**。

其余 32 条都不在这 432 个发行版里。其中 11 条是恶意包记录。另外包括 praisonaiagents 的 PYSEC-2026-2946 就地更新，以及 litellm、snowflake-connector-python、lightgbm、snowflake-snowpark-python、mlflow、numcodecs、mcp-remote、gradio、transformers、sentry、ray、reviewboard / djblets、tensorflow 和 WMAgent 相关发行版的公告。这些包都不在本次锁定闭包里。

这次变化使有公告的发行版从 62 个变为 63 个，生产受影响发行版从 54 个变为 55 个，监控命中从 36/263 变为 37/263。新增的受影响发行版是 docutils 0.20.1。orjson 3.10.18 上次已经算受影响，这次只是从未定级改为已定级，并因此进入严重顶格名单。

本次全量包没有再改 uv 的 [GHSA-hq85-5cpj-mr62](https://github.com/advisories/GHSA-hq85-5cpj-mr62)。该公告的 `modified` 仍是 2026-12-07 22:10:41 UTC，修复版本仍是 0.13.4。PyPI 上当前的 uv 发行版是 **0.14.0**，高于该修复版本，也高于这次全量包里其余未撤回 uv 公告的修复版本。未撤回的 PyPI uv 公告没有一条能打到 0.14.0。PyPI 上当前的 orjson 发行版仍是 **3.13.0**。监控和日志的 Dockerfile 仍从 `ghcr.io/astral-sh/uv:latest` 复制安装器，uv 没有写进 Python 锁文件，业务代码也没有 `import uv`。本次没有解析该镜像标签的摘要，所以不能把镜像里的 uv 版本写成已经核对过。

2026-12-12 那 10 条 Django 公告的范围仍从 5.2、6.0 或 6.1 起，日志 **4.2.22**、监控 **4.2.27**、基础库 **4.2.29** 都不落入。严重项仍是 [GHSA-c7wh-8726-4mmj](https://github.com/advisories/GHSA-c7wh-8726-4mmj)（CVE-2026-132092），修复版本是 **5.2.20**、**6.0.11** 和 **6.1.4**。当前代码里没有 `django.contrib.gis`。

已定级、并且打到当前生产版本的记录里，`modified` 最晚的是 2026-12-22 进入全量包的 orjson、Pillow 和 docutils 公告。在这之前，最晚的仍是 2026-12-20 就地更新的两条 python-multipart 公告（2026-12-20 20:12:52 UTC）。certifi 的 [GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2) 仍是 2026-12-03 18:11:06 UTC。

certifi 这条公告的别名仍是 **CVE-2026-144304** 和 PYSEC-2026-4320，只计一次。等级仍是严重，修复版本仍是 **2026.10.18**。Pillow **11.2.1** 现为 5 条严重、37 条高、19 条中，严重项的修复版本仍是 **13.0.0**。新增中危的 `last_affected` 也是 13.0.0，当前最新发行版仍落入。aiohttp **3.11.18** 仍是 13 条高、21 条中、16 条低，高危修复版本仍是 **3.14.4**。业务代码没有 `import aiohttp`。orjson 原有的高危修复点仍是 **3.11.6**，盖不住这次已定级的 3 条新公告，详见优先处理第 8 节。

filelock 的等级和 2026-12-13 相同，本次全量包没有再改它的记录。基础库 **3.25.1** 仍是 1 条高、10 条中、25 条低，高危仍是 [GHSA-v4x8-3wr5-3wq8](https://github.com/advisories/GHSA-v4x8-3wr5-3wq8)，修复版本 **4.2.1**。监控开发锁里的 **3.18.0** 仍是 8 条中、23 条低。2026-12-05 那 27 条同时落到这两个版本：4 条中、23 条低。除 [GHSA-386w-3w6q-9c53](https://github.com/advisories/GHSA-386w-3w6q-9c53)（CVE-2026-144405，低，修复 **4.2.12**）以外，这 27 条的修复版本都是 **4.3.0**。另外 4 条当前版本不计入，修复版本也都是 **4.3.0**。其中 3 条从 4.2.1 引入：[GHSA-69rv-9gxw-r2jh](https://github.com/advisories/GHSA-69rv-9gxw-r2jh)、[GHSA-gvhc-qmqx-22pq](https://github.com/advisories/GHSA-gvhc-qmqx-22pq) 为低，[GHSA-jcf5-mpj4-xfg8](https://github.com/advisories/GHSA-jcf5-mpj4-xfg8) 为中。1 条从 4.2.12 引入：[GHSA-x9cq-qqfm-8972](https://github.com/advisories/GHSA-x9cq-qqfm-8972)，低，描述的是 Windows 上的异步取消。只升到 4.2.1 会新命中前 3 条，不会命中从 4.2.12 引入的那条；升到 4.2.12 会命中全部 4 条，而且都还没有被修复。filelock 不在生产闭包里，由监控的 virtualenv 20.30.0、基础库的 virtualenv 21.2.0 和 python-discovery 带入。仓库里没有 `import filelock`。

按已审核 GHSA 合并之后，生产受影响发行版是 **55** 个，其中 7 个在已定级公告里的最高等级是严重：anyio 4.9.0、certifi 2025.1.31、certifi 2026.2.25、django 4.2.22、langchain-core 0.3.75、orjson 3.10.18、pillow 11.2.1。包命中是监控 37/263、基础库 13/97、日志 12/84。只出现在开发或测试依赖里的受影响发行版仍是 8 个。去重后的已定级运行时公告是 **268** 条：严重 10、高 121、中 99、低 38。把 2026-12-17 那 6 条 Django 公告拿掉后，计数是 262 条（10 / 121 / 94 / 37）。

直接引用已按当前修订复核。相对上次扫描的 14 个提交里，新增的非测试导入是 `bkmonitor/ai_whale/mcp/alert_evidence.py` 的 `import promql_parser`，用于解析告警取证里的 PromQL 片段。promql-parser **0.12.0** 仍没有未撤回公告。原有调用还在：`bkmonitor/packages/monitor_web/k8s/resources.py` 的 `batch_trend_queries` 用 `promql_parser.parse` 和 `walk` 给 Kubernetes 趋势查询分批，`bkmonitor/metadata/models/record_rule/v4/resolver.py` 对预计算表达式调用 `promql.parse` 和 `promql.transform`，`bkmonitor/packages/fta_web/alert/promql.py` 和 `bkmonitor/kernel_api/resource/metric_find_diagnostic.py` 也直接使用 `promql_parser`。`bkmonitor/api/bkdata/default.py` 的 `ListDatabusForRefresh.stream_json_decoder` 仍用 `ijson.parse` / `ijson.items`。`bkmonitor/settings.py` 仍通过 `monkey.patch_all` 把 `json` 换成 `patches/json.py`，ujson 可导入时由它实现 `load` / `dump` / `loads` / `dumps`。代码里没有 `OAuthClientProvider`、`django.contrib.gis`、`get_asgi_application`，也没有直接导入 `aiohttp`、PyPI 的 `mcp`、`starlette`、`filelock`、`orjson` 或 `docutils`。仓库里的 MCP 代码仍在 `kernel_api.unified_mcp`、`kernel_api.resource.rum_mcp` 和 `ai_whale.mcp`，不是 PyPI 上的 `mcp`。`bklog/ai_agent` 仍是指向仓库根 `ai_agent` 的符号链接。没有搜到业务代码直接调用 LangChain 的 `dumps` / `loads`。诊断代理里的 `_load_prompt` 是本地方法，读取仓库自带的 markdown，不是 LangChain 的 `load_prompt`。`ai_agent` 里 `hermes_core` 的导入仍在 `services/component_tools.py`、`services/observability_tools.py`、`services/tool_presentation.py`、`services/hermes_executor.py` 和 `services/prompt_suggestions.py`。

`ai_agent/services/direct_diagnosis.py` 的 `_record_messages` 仍在追踪 span 还在记录时尝试 `from bkai_otel_hermes.bootstrap import get_content_policy` 和 `from bkai_otel_hermes.content import captured_messages`，失败只记一条日志。`hermes_executor.py` 原有的 `from bkai_otel_hermes import instrument_sdk` 还在。`ai_agent/services/direct_trace.py` 仍在记录追踪时尝试 `get_content_policy`，以及 `from bkai_otel_hermes.content import captured_array, captured_json`，失败只记一条日志；同文件还导入了已经锁定的 `opentelemetry.trace`。`bkai-otel-hermes` 和 `bkai-hermes-core` 由镜像参数 `AI_AGENT_HERMES_ENABLED` 可选安装，默认构建不装。Dockerfile 在打开该参数时默认安装 `bkai-hermes-core==0.8.2.dev1` 和 `bkai-otel-hermes==1.3.0`。这两个发行版没有写进锁文件，也不在 432 个发行版里。全量包里没有 `bkai-otel-hermes`、`bkai-hermes-core` 或 `hermes-core` 的 PyPI 公告。hermes-agent 的 [GHSA-xq87-v97r-jw5g](https://github.com/advisories/GHSA-xq87-v97r-jw5g) 这次没有再改，它属于另一个发行版，仓库没有这个依赖。

范围规则和上次相同。实时查询仍会带回对应的 PYSEC；按已审核 GHSA 的范围排除后，不计入的别名仍是 [GHSA-6269-cqxg-mhhv](https://github.com/advisories/GHSA-6269-cqxg-mhhv)、[GHSA-ccfx-mfmx-2fx9](https://github.com/advisories/GHSA-ccfx-mfmx-2fx9)、[GHSA-4f8h-vr72-p32c](https://github.com/advisories/GHSA-4f8h-vr72-p32c)，以及监控 cryptography 44.0.2 上的 [GHSA-m2h6-j472-rp4c](https://github.com/advisories/GHSA-m2h6-j472-rp4c)。mistune 的 CVE-2026-44898 / CVE-2026-44899 只覆盖 3.2.0。cryptography 的 CVE-2026-69248 从 45.0.0 起，只算基础库 46.0.5。virtualenv 的 CVE-2026-113713 只覆盖 21.14.8 和 21.14.9，15.2、20.30.0、21.2.0 不计入。15.2 和 20.30.0 仍有中危 CVE-2026-22702，修复版本 20.36.1。

下面各节里，除 orjson、Pillow、docutils 和 promql-parser 的新增调用外，生产锁定版本和公告条数与 2026-12-21 的报告相同。2026-12-12 的 10 条 Django 公告仍不进入 4.2 计数。2026-12-17 的 6 条仍进入 4.2 计数，见优先处理第 1 节。GHSA-8rmj-xgq5-w9qm 这次没有再改，也不进入 4.2 计数。mistune 的 GHSA-h7ww-273w-6cm8 这次没有再改，仍算在原有高危条数里，修复点 3.3.0 低于现有的 3.3.4 覆盖点。开发依赖里的 filelock 若要盖住已命中的公告以及上面这 4 条尚未命中的公告，需要到 **4.3.0**。只升到 4.2.1 盖不住已命中的中危和低危，还会新命中 3 条。

## 优先处理

下面按「生产会装上，并且项目确实会走到」排序。

### 1. Django：日志仍有严重 SQL 注入，监控 4.2.27 仍低于后续 SQL 注入修复点

三条线都直接使用 Django。日志钉在 **4.2.22**，监控镜像是 **4.2.27**，基础库单独锁定是 **4.2.29**。这三处版本和上次相同。三条线的严重、高、中、低条数也和 2026-12-21 相同。

[GHSA-frmv-pr5f-9mcr](https://github.com/advisories/GHSA-frmv-pr5f-9mcr)（CVE-2025-64459）为严重。公告说明 `QuerySet` 与 `Q` 对象的 `_connector` 参数存在 SQL 注入，4.2 分支的修复版本是 **4.2.26**。因此只有日志的 4.2.22 仍落在这个修复点之前。日志这一版另有 9 条高、7 条中、11 条低。

监控 4.2.27 已经越过 4.2.26，但仍有两条高危 SQL 注入，修复版本都是 **4.2.28**：

- [GHSA-mwm9-4648-f68q](https://github.com/advisories/GHSA-mwm9-4648-f68q)（CVE-2026-1207）
- [GHSA-gvg8-93h5-g6qq](https://github.com/advisories/GHSA-gvg8-93h5-g6qq)（CVE-2026-1287）

| 组件 | 锁定版本 | 直接引用 | 严重 / 高 / 中 / 低 | 4.2 线上仍未盖住的代表修复点 |
| --- | --- | --- | --- | --- |
| 日志 | 4.2.22 | 是 | 1 / 9 / 12 / 12 | 4.2.26 起，后续公告更高 |
| 监控镜像 | 4.2.27 | 是 | 0 / 6 / 10 / 11 | 4.2.28 的 SQL 注入，以及 4.2.29、4.2.30 |
| 基础库锁文件 | 4.2.29 | 是 | 0 / 3 / 9 / 7 | 4.2.30 |

三条线共有的、OSV 没有给出 4.2 修复版本的高危是 [GHSA-wvqv-fj8w-qmhm](https://github.com/advisories/GHSA-wvqv-fj8w-qmhm)（CVE-2026-15307）。公告范围写成从旧版本修到 **5.2.17**，以及 6.0 线上的 **6.0.8**，描述的是 GeoDjango 空间查询。当前非测试代码里没有 `django.contrib.gis`。升到 4.2.30 不能从 OSV 记录里消掉这一条。

2026-12-12 新增的 10 条 Django 公告也没有 4.2 范围，已审核引入版本是 5.2、6.0 或 6.1。严重项 [GHSA-c7wh-8726-4mmj](https://github.com/advisories/GHSA-c7wh-8726-4mmj)（CVE-2026-132092）的修复版本是 **5.2.20**、**6.0.11** 和 **6.1.4**。高危 [GHSA-fh3p-824r-m74q](https://github.com/advisories/GHSA-fh3p-824r-m74q) 的修复版本相同。这 10 条不改变下面「先把三条线的 4.2 升到 4.2.30」的顺序。详情见上面的差异说明。

2026-12-18 就地更新的 [GHSA-8rmj-xgq5-w9qm](https://github.com/advisories/GHSA-8rmj-xgq5-w9qm)（CVE-2026-15920）同样没有 4.2 范围。已审核引入版本是 5.2、6.0 和 6.1a1，修复版本是 **5.2.17**、**6.0.8** 和 **6.1**。公告描述的是 Django admin 把 `URLField` 渲染成链接时未校验 URL。监控配置启用了 `django.contrib.admin`，日志配置里这一项是注释掉的。仓库里没有搜到 `models.URLField`；现有 `URLField` 出现在 DRF serializer 和 filtersets 的字段映射里。这条不改变三条线当前的 4.2 计数。

2026-12-17 新进入全量包的 6 条则把范围写成 `< 5.2.18` 或 `< 5.2.19`，三条线的 4.2 都落入。公告正文写的是 5.2、6.0 和 6.1 上发现的问题，并说明 4.2 等更早系列没有评估、可能受影响。OSV 没有给出 4.2 修复版本，升到 4.2.30 仍留在这些范围里。要离开已发布的范围，需要到 **5.2.19**、**6.0.10** 或 **6.1.3**。

| 公告 | 等级 | CVE | 已审核修复版本 | 项目里的落点 |
| --- | --- | --- | --- | --- |
| [GHSA-76g2-x83x-73r7](https://github.com/advisories/GHSA-76g2-x83x-73r7) | 中 | CVE-2026-84429 | 5.2.18 / 6.0.9 / 6.1.2 | `parse_header_parameters()`。监控 `bkmonitor/packages/apm_web/trace/views.py` 在链路详情里用它解析 `Accept-Encoding` |
| [GHSA-mxcg-2f2x-4q92](https://github.com/advisories/GHSA-mxcg-2f2x-4q92) | 中 | CVE-2026-77050 | 5.2.18 / 6.0.9 / 6.1.2 | `get_supported_language_variant()` 的语言码缓存。仓库没有直接调用 |
| [GHSA-x869-hccf-fv7r](https://github.com/advisories/GHSA-x869-hccf-fv7r) | 中 | CVE-2026-87975 | 5.2.18 / 6.0.9 / 6.1.2 | 可编辑主键的 model formset。仓库没有 `BaseModelFormSet` |
| [GHSA-7cqx-w4gp-37v7](https://github.com/advisories/GHSA-7cqx-w4gp-37v7) | 中 | CVE-2026-87890 | 5.2.18 / 6.0.9 / 6.1.2 | GeoDjango 空间查找。仓库没有 `django.contrib.gis` |
| [GHSA-c37w-4pqp-2hm7](https://github.com/advisories/GHSA-c37w-4pqp-2hm7) | 中 | CVE-2026-114582 | 5.2.19 / 6.0.10 / 6.1.3 | GeoDjango `SpatialReference`。仓库没有 `django.contrib.gis` |
| [GHSA-rpcg-ffqj-qpjw](https://github.com/advisories/GHSA-rpcg-ffqj-qpjw) | 低 | CVE-2026-113593 | 5.2.19 / 6.0.10 / 6.1.3 | 缓存中间件和 `cache_page()`。仓库没有这两处引用 |

另外两条要到 **4.2.30** 才从 4.2 线上消失：

- [GHSA-933h-hp56-hf7m](https://github.com/advisories/GHSA-933h-hp56-hf7m)：SGI 请求在 `Content-Length` 缺失或偏小时可能绕过上传体积限制。监控由 Gunicorn 以 WSGI 方式提供服务，这条比下面的 ASGI 公告更接近现有部署。
- [GHSA-mvfq-ggxm-9mc5](https://github.com/advisories/GHSA-mvfq-ggxm-9mc5)：ASGI 请求头里下划线与连字符的混淆。仓库里没有 `get_asgi_application`。

日志 `bklog/apps/log_admin_resource/handlers/model_query.py` 的 `_normalize_filter` 对字段和 lookup 做了白名单，并拒绝跨关系过滤。监控 `kernel_api/rpc/functions/bkm_cli/db.py` 同样先按模型白名单整理 filter，再交给 `QuerySet.filter`。这两处只约束各自的只读查询，不能代替升级 Django。

### 2. certifi：严重，HTTPS 校验会用到

业务代码没有 `import certifi`。Elasticsearch、Kubernetes 客户端、requests 和 httpx 用它做证书校验。

[GHSA-6q48-6c7w-9gw2](https://github.com/advisories/GHSA-6q48-6c7w-9gw2)（CVE-2026-144304）为严重：打包进去的 emSign 根证书对应的中间证书密钥已不可信。修复版本 **2026.10.18**。这条 CVE 是 2026-12-03 18:11 UTC 补上的，和 PYSEC-2026-4320 是同一条公告。

| 组件 | 锁定版本 | 是否低于修复版本 |
| --- | --- | --- |
| 监控镜像 | 2025.1.31 | 是 |
| 基础库锁文件 | 2026.2.25 | 是 |

监控镜像用的是更旧的 2025.1.31。日志的 `requirements.txt` 没有钉 certifi。

### 3. Pillow 11.2.1：严重，已安装，水印功能会调用

监控和基础库都把 Pillow 钉在 **11.2.1**。该版本现有 **5 条严重、37 条高、19 条中**。严重项的修复版本都是 **13.0.0**。基础库声明了 `pillow<11.3`，这个上限挡着 13.0.0。高危 [GHSA-xcvg-w56q-r89m](https://github.com/advisories/GHSA-xcvg-w56q-r89m) 和中危 [GHSA-wqgw-9xfh-qf2g](https://github.com/advisories/GHSA-wqgw-9xfh-qf2g) 的记录在 2026-11-27 被修改过，等级和修复版本没有变。

严重公告：

| 公告 | 影响（公告摘要） |
| --- | --- |
| [GHSA-5x8w-8jj5-q52h](https://github.com/advisories/GHSA-5x8w-8jj5-q52h) | FlashPix JPEG 解码堆缓冲区溢出 |
| [GHSA-8g5g-8vmr-9782](https://github.com/advisories/GHSA-8g5g-8vmr-9782) | JPEG 解码堆缓冲区溢出 |
| [GHSA-332p-7hrc-92wf](https://github.com/advisories/GHSA-332p-7hrc-92wf) | 把 TIFF 保存到 `BytesIO` 时的堆缓冲区溢出 |
| [GHSA-v9pv-5gc8-w2m6](https://github.com/advisories/GHSA-v9pv-5gc8-w2m6) | 多帧加载器在模式切换后复用已失效的原生图像内存 |
| [GHSA-w889-685w-c8fh](https://github.com/advisories/GHSA-w889-685w-c8fh) | 调用 Ghostscript 时的参数注入 |

2026-12-22 新增的中危 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)（CVE-2026-137940）描述的是 `ImageMath` 对 mode-I 图像做整数除法或取模时，遇到特定操作数会触发硬件异常。范围写成 `last_affected` **13.0.0**，没有修复版本。PyPI 上当前的 Pillow 发行版就是 13.0.0，实时查询仍返回这一条。仓库业务代码没有调用 `ImageMath`。

直接引用是本地绘制水印，输出 PNG，不是打开外部图片：

- `bkmonitor/packages/utils/signature.py` 使用 `Image.new`、`ImageDraw`、`ImageFont`，再 `save(..., "PNG")`
- `bklog/apps/utils/image.py` 同样绘制水印。日志的 `requirements.txt` **没有声明** Pillow，但代码导入了 `PIL`
- 仓库里唯一的 `Image.open` 在 `bkmonitor/scripts/verify_pillow_build.py`，用于镜像构建校验

解码类缺陷在当前业务调用点上没有直接入口。字体渲染、旋转、粘贴和 PNG 保存仍走这套已安装的库。

### 4. LangChain：监控镜像上的严重项已经离开 0.3.86，日志仍停在 0.3.75

`langchain-core` 在两条线上版本已经分开。

| 组件 | 锁定版本 | 严重 / 高 / 中 / 低 | 说明 |
| --- | --- | --- | --- |
| 监控镜像 | **0.3.86** | 0 / 1 / 0 / 1 | 0.3 线上的严重项和反序列化高危已经越过 |
| 日志 | **0.3.75** | 1 / 3 / 1 / 1 | 仍低于 0.3.81 |

日志上的严重项是 [GHSA-c67j-w6g6-q2cm](https://github.com/advisories/GHSA-c67j-w6g6-q2cm)（CVE-2025-68664）：序列化接口在 `dumps` / `loads` 路径上可被用于提取密钥。0.3 分支的修复版本是 **0.3.81**。同一旧版本上还有：

| 公告 | 等级 | 0.3 修复版本 | 说明 |
| --- | --- | --- | --- |
| [GHSA-6qv9-48xg-fc7f](https://github.com/advisories/GHSA-6qv9-48xg-fc7f) | 高 | 0.3.80 | 提示词模板的属性访问 |
| [GHSA-pjwx-r37v-7724](https://github.com/advisories/GHSA-pjwx-r37v-7724) | 高 | 0.3.85 | `load()` 允许名单过宽时的反序列化 |
| [GHSA-qh6h-p6c9-ff54](https://github.com/advisories/GHSA-qh6h-p6c9-ff54) | 高 | 无，公告只写到 1.2.22 | 旧的 `load_prompt` 路径处理 |

监控 0.3.86 只剩最后这一条高危和一条低危。`load_prompt` 在 0.3 上没有修复版本。若日志继续留在 0.3，至少要评估到 **0.3.85** 才能盖住严重项和反序列化高危。

直接引用：

- `ai_agent/llm/__init__.py` 导入 `langchain_core.callbacks.BaseCallbackHandler` 和 `langchain_openai.ChatOpenAI`。日志通过符号链接使用同一份代码，并且在 `requirements.txt` 里钉了 `langchain-core==0.3.75`
- `bkmonitor/metadata/agents/diagnostic/metadata_diagnostic_agent.py` 导入 `langchain.agents.Tool`。同文件的 `_load_prompt` 读取本地 markdown，不是 LangChain 的 `load_prompt`

没有搜到业务代码直接调用 LangChain 的 `dumps` / `loads`。监控镜像已经装上 0.3.86；日志安装的仍是 0.3.75。

`langchain==0.3.27` 在监控和日志上都有高危 [GHSA-3644-q5cj-c5c7](https://github.com/advisories/GHSA-3644-q5cj-c5c7)：公开 prompt 拉取会反序列化不受信任的清单。0.3 修复版本是 **0.3.30**。同一条公告在 langsmith 0.3.45 上的修复点是 0.8.0。langsmith 上文件读取那条高危 [GHSA-f4xh-w4cj-qxq8](https://github.com/advisories/GHSA-f4xh-w4cj-qxq8) 的修复点是 **0.8.18**。

同一条 `aidev` 链还带入 `aiohttp==3.11.18`。它现在有 **13 条高、21 条中、16 条低**。13 条高危的修复版本是 **3.14.4**。其中四条的 OSV 记录在 2026-11-24 被修改过，等级和修复版本没有变，见上面的差异说明。业务代码没有 `import aiohttp`，也没有用它启动 HTTP 服务。

### 5. 监控镜像上的 urllib3 仍停在 1.26.20

日志已经把 urllib3 钉在 **2.8.0**，这次查询没有命中公告。监控和基础库锁定的是 **1.26.20**，有 6 条高、1 条中。盖住这 6 条高危的版本是 **2.8.0**。其中两条修复点高于 2.6.3：

- [GHSA-8988-9cw3-xx77](https://github.com/advisories/GHSA-8988-9cw3-xx77)：HTTPS 代理的 TLS 配置可能被忽略或覆盖，修复版本 2.8.0
- [GHSA-vxq7-64xx-v4gw](https://github.com/advisories/GHSA-vxq7-64xx-v4gw)：`stream()` / `read_chunked()` 会把没有上限的 chunk-size 行放进内存，修复版本 2.8.0

另外两条仍可作为代表：

- [GHSA-2xpw-w6gg-jr37](https://github.com/advisories/GHSA-2xpw-w6gg-jr37)：流式接口对高度压缩数据的处理不当，修复版本 2.6.0
- [GHSA-38jv-5279-wg99](https://github.com/advisories/GHSA-38jv-5279-wg99)：跟随重定向时解压保护可被绕过，修复版本 2.6.3

业务代码直接使用它，例如 `bkmonitor/metadata/utils/es_tools.py` 和基础库同名文件里的 `Retry`，以及 `bkmonitor/kernel_api/rpc/functions/admin/kubernetes_pods.py` 的 `Timeout`。Elasticsearch 5/6/7 客户端、requests、Kubernetes 客户端也会加载它。

1.26 系列落后于这些修复点。升到 2.6.3 或 2.7.0 仍会留下上面两条 2.8.0 的高危。旧的 Elasticsearch 客户端仍在依赖树上，升级前需要确认它们能否接受 urllib3 2.8。

### 6. ujson：监控用它替换了标准库 json

监控 **5.7.0**、日志 **5.9.0**，都有 3 条高、1 条中。3 条高危的修复版本是 **5.12.1**。中危 [GHSA-3j69-69wj-xqx2](https://github.com/advisories/GHSA-3j69-69wj-xqx2) 要到 **5.13.0**，描述的是 `dumps` 会接受残缺的 UTF-8 并静默改写。

[GHSA-c38f-wx89-p2xg](https://github.com/advisories/GHSA-c38f-wx89-p2xg) 是写出失败时的内存泄漏。监控在 `settings.py` 里通过 `monkey.patch_all` 把 `json` 换成 `patches/json.py`，其中 `load` / `dump` / `loads` / `dumps` 会调用 ujson。日志多个查询与导出路径直接 `import ujson`。

2026-12-21 进入全量包的 [GHSA-8g3h-c45c-7pg3](https://github.com/advisories/GHSA-8g3h-c45c-7pg3) 把发行版名称写成 ultrajson，低，修复 **6.0.0**，描述的是带 `default` 回调的序列化在失败路径上泄漏引用。对当前两个 ujson 锁定版本的实时查询没有返回这一条。仓库里也没有搜到给 `ujson.dumps` 传入 `default` 的调用。

### 7. mistune：日志会调用 3.x 解析器，高危覆盖点是 3.3.4

日志钉 **3.0.2**（8 条高、9 条中），监控锁 **0.8.4**（7 条高、9 条中）。能盖住当前高危的版本是 **3.3.4**。CVE-2026-44898 和 CVE-2026-44899 的已审核范围只有 3.2.0，当前这两个锁定版本不计入这两条中危。监控 `mistune<3`，这个上限挡着 3.3.4。版本和上次相同，两条 2026-11-19 的高危仍在范围内：

- [GHSA-ww7q-mxrj-5ffg](https://github.com/advisories/GHSA-ww7q-mxrj-5ffg)：内联图片解析的二次方 CPU 消耗
- [GHSA-phmp-hrw4-r36r](https://github.com/advisories/GHSA-phmp-hrw4-r36r)：空标签链接的括号扫描

OSV 的影响范围写成 `< 3.3.4`，所以 0.8.4 和 3.0.2 都被标成受影响。公告正文描述的是 3.x 解析器。日志 `bklog/version_log/utils.py` 用 `mistune.create_markdown` 解析部署目录里的版本说明 markdown，和这条描述一致；输入来自仓库自带的 md 文件，不是请求体。监控业务代码没有 `import mistune`，但 `bkmonitor/urls.py` 挂了 `version_log`，而 `django-versionlog` 依赖 `mistune<3`。

此前已有的高危 [GHSA-4j32-57v6-6g45](https://github.com/advisories/GHSA-4j32-57v6-6g45) 在 3.3.0 修复，升到 3.3.4 可以一并盖住。

[GHSA-h7ww-273w-6cm8](https://github.com/advisories/GHSA-h7ww-273w-6cm8)（CVE-2026-115355，另有别名 CVE-2026-150662）也在这条 3.3.0 修复点上。它 2026-10-23 发布，OSV 在 2026-12-12 16:10 UTC 更新过记录，2026-12-16 15:00 UTC 又更新了一次。已审核等级仍是高，修复版本仍是 3.3.0。公告描述的是 Include 指令的路径穿越，以及错误信息和被包含内容未转义。0.8.4 和 3.0.2 都落入，已经算进上面的 7 条高和 8 条高。日志当前用 `create_markdown` 解析部署目录里的版本说明，没有启用 Include 插件；这条和上面的解析器缺陷都要靠升级离开受影响范围。监控 `mistune<3` 仍挡着 3.3.4。

### 8. orjson 3.10.18：严重项已有已审核等级，上游最新版仍受影响

监控镜像里的 orjson 是 **3.10.18**，由 langsmith **0.3.45** 在 CPython 上带入，挂在默认组 `aidev` 上。业务代码没有 `import orjson`。已定级公告现为 **1 条严重、2 条高、1 条中**。原有高危仍是 [GHSA-hx9q-6w63-j58v](https://github.com/advisories/GHSA-hx9q-6w63-j58v)，修复版本 **3.11.6**。另外 3 条的范围都写到 `last_affected` **3.13.0**，没有 `fixed` 事件。公告写明上游 3.13.0 仍未修复。PyPI 上当前的 orjson 发行版就是 3.13.0。

| 公告 | 等级 | CVE | 当前 3.10.18 | 影响（公告摘要） |
| --- | --- | --- | --- | --- |
| [GHSA-x24x-6cph-g679](https://github.com/advisories/GHSA-x24x-6cph-g679) | 严重 | CVE-2026-120506 | 落入，3.10.6 至 3.13.0 | 紧凑序列化在关闭嵌套数组时可能写出缓冲区 |
| [GHSA-8w9h-qcf8-jg86](https://github.com/advisories/GHSA-8w9h-qcf8-jg86) | 高 | CVE-2026-111182 | 落入，2.0.10 至 3.13.0 | `loads` 可能把 JSON 对象的一个键换成另一个键 |
| [GHSA-hx9q-6w63-j58v](https://github.com/advisories/GHSA-hx9q-6w63-j58v) | 高 | CVE-2025-67221 | 落入，修复 3.11.6 | 深层嵌套 JSON 没有递归上限 |
| [GHSA-xx49-6mph-j9xm](https://github.com/advisories/GHSA-xx49-6mph-j9xm) | 中 | CVE-2026-111189 | 落入，3.5.0 至 3.13.0 | 解码已经释放的 memoryview 时读取已释放内存 |

[GHSA-gxwc-9pfr-x84p](https://github.com/advisories/GHSA-gxwc-9pfr-x84p)（CVE-2026-111186）为高，只覆盖 3.12.0 和 3.13.0，当前锁定的 3.10.18 不计入；升到当前最新的 3.13.0 会新命中这一条，而且它同样没有修复版本。

升到 3.11.6 只能盖住原有那条递归上限高危，盖不住另外 3 条。披露建议在上游修复前改用标准库 `json` 或 `pydantic_core`。仓库没有直接导入 orjson，镜像里会调用它的是 langsmith。

### 9. docutils 0.20.1：监控镜像会安装，业务代码没有直接导入

监控锁里的 docutils 是 **0.20.1**，由直接依赖 `apigw-manager==4.2.4` 带入，进入生产闭包。基础库运行时和日志直接 pin 里没有这个发行版。日志钉的是 `apigw-manager==4.1.0`，传递依赖没有锁文件，本次没有核对日志环境实际装上的 docutils 版本。

| 公告 | 等级 | CVE | 修复版本 | 影响（公告摘要） |
| --- | --- | --- | --- | --- |
| [GHSA-c3cf-rq9c-2hg9](https://github.com/advisories/GHSA-c3cf-rq9c-2hg9) | 高 | CVE-2026-144963 | 0.23.1 | LaTeX writer 可通过图片 URI 注入 TeX |
| [GHSA-v94f-35v7-v735](https://github.com/advisories/GHSA-v94f-35v7-v735) | 中 | CVE-2026-144966 | 0.23.1 | HTML writer 未转义图片 alt 文本 |

两条都要求把不受信任的 reStructuredText 交给对应 writer。仓库业务代码没有 `import docutils`。监控通过 `apigw_manager` 做网关 JWT 认证，当前调用点不是把请求体交给 docutils 渲染。包仍会装进监控镜像。PyPI 上当前的 docutils 发行版是 **0.23.2**。

## 其余高危：生产已安装

下表每个包只列代表公告。数量是该锁定版本上等级为「高」的公告条数。「修复版本」取能盖住这些高危的版本；个别包的中危或低危还要更高，已在说明里标出。

| 组件 | 包 | 锁定版本 | 角色 | 直接引用 | 高 | 修复版本 | 代表公告 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 监控 / 基础库 | cryptography | 44.0.2 / 46.0.5 | 传递（bk-crypto-python-sdk、blue-krill、blueapps） | 业务代码否，测试有 | 4 / 3 | 48.0.1 起，部分要到 50.0.0 | [GHSA-537c-gmf6-5ccf](https://github.com/advisories/GHSA-537c-gmf6-5ccf) 轮子内带的 OpenSSL 有已知问题。加密能力通过 bk-crypto SDK 使用。基础库 46.0.5 另有两条中危：[GHSA-m2h6-j472-rp4c](https://github.com/advisories/GHSA-m2h6-j472-rp4c) 修复 49.0.0，[GHSA-p423-j2cm-9vmq](https://github.com/advisories/GHSA-p423-j2cm-9vmq) 修复 46.0.7。已审核 GHSA 的引入版本是 45.0.0，监控 44.0.2 不在这个范围内。同 CVE 的 PYSEC 把范围写成从 0 起 |
| 监控 / 基础库 | pyasn1 | 0.6.1 / 0.6.2 | 传递（rsa、pyasn1-modules） | 否 | 9 / 8 | 0.6.5 | [GHSA-2qm8-x737-gmw5](https://github.com/advisories/GHSA-2qm8-x737-gmw5) BER 解码存在二次方 CPU 消耗 |
| 监控、日志、基础库 | djangorestframework | 3.15.1 / 3.15.2 | 直接依赖 | 是 | 3 | 3.18.2 | [GHSA-33wh-fxxf-88vv](https://github.com/advisories/GHSA-33wh-fxxf-88vv) `Accept` 协商可造成明显 CPU 消耗。基础库 `djangorestframework<3.16.0` 挡着 3.18.2 |
| 监控、日志、基础库 | kafka-python | 1.4.6 / 2.0.2 | 直接依赖 | 是 | 2 | 2.3.2 | [GHSA-2jcm-hq8r-84wx](https://github.com/advisories/GHSA-2jcm-hq8r-84wx) SCRAM 迭代次数未限制。监控 metadata 的数据源与存储代码直接导入 |
| 监控 | dnspython | 2.6.1 | 直接依赖 | 是 | 2 | 2.9.2 | [GHSA-45c3-73f7-pv4m](https://github.com/advisories/GHSA-45c3-73f7-pv4m) 域名解析可造成过高 CPU，这条在 2.9.0 修复。另一条高危 [GHSA-vvf4-9x63-8xvv](https://github.com/advisories/GHSA-vvf4-9x63-8xvv) 要到 2.9.2。调用点是 `bkmonitor/bkmonitor/utils/dns_resolve.py`，目前只被 `transfer_story.py` 用来解析 `settings.TRANSFER_HOST` |
| 监控 | mako | 1.3.10 | 传递（blueapps） | 是 | 2 | 1.3.12（另有中危到 1.4.2） | [GHSA-2h4p-vjrc-8xpq](https://github.com/advisories/GHSA-2h4p-vjrc-8xpq) `TemplateLookup` 的路径处理。监控模板后端 `packages/monitor_web/core/template/backends/mako.py` 直接使用。高危和那条中危描述的都是 Windows 路径 |
| 监控 / 基础库 | msgpack | 1.1.0 / 1.1.2 | 传递（influxdb） | 否 | 2 | 1.2.3 | [GHSA-6v7p-g79w-8964](https://github.com/advisories/GHSA-6v7p-g79w-8964) 捕获错误后重复使用 `Unpacker` 时越界读取，这条在 1.2.1 修复。另一条高危要到 1.2.3 |
| 监控 / 基础库 | oauthlib | 3.2.2 / 3.3.1 | 传递（requests-oauthlib） | 否 | 1 / 2 | 4.0.0 / 4.0.1 | [GHSA-3jp2-3mrg-2vxc](https://github.com/advisories/GHSA-3jp2-3mrg-2vxc) 只影响 3.3.0 及以上：设备流程中，知道合法 client ID 即可能取回 Bearer token。监控 3.2.2 的那条高危修复点是 4.0.0 |
| 日志 / 监控 | protobuf | 3.20.3 / 3.19.5 | 直接依赖 | 否 | 2 | 5.29.6 | [GHSA-7gcm-g887-7qv7](https://github.com/advisories/GHSA-7gcm-g887-7qv7) JSON 递归深度限制可被绕过。另一条高危在 4.25.8 已修复，5.29.6 可以同时盖住。OpenTelemetry 把 protobuf 留在 3.x |
| 监控 | mcp | 1.27.1 | `aidev` 直接钉死，也由 langchain-mcp-adapters 带入 | 否 | 4 | 1.30.0 | [GHSA-qx49-fqc8-xw99](https://github.com/advisories/GHSA-qx49-fqc8-xw99) OAuth 客户端可能把凭据交给 MCP 服务端指定的授权服务器。仓库里没有 `OAuthClientProvider`。另外两条高危要到 1.27.2，WebSocket Host/Origin 那条要到 1.28.1。四条中危的修复点也是 1.30.0 |
| 监控 | python-multipart | 0.0.20 | 传递（mcp） | 否 | 3 | 0.0.30（另有低危到 0.0.31） | [GHSA-5rvq-cxj2-64vf](https://github.com/advisories/GHSA-5rvq-cxj2-64vf) 查询串解析存在二次方 CPU 消耗。[GHSA-wp53-j4wj-2cfg](https://github.com/advisories/GHSA-wp53-j4wj-2cfg) 仍是高，修复 0.0.22，已经算在这 3 条里；公告写明默认配置不受影响 |
| 监控 | starlette | 0.50.0 | `aidev` 直接钉死，也由 mcp 带入 | 否 | 2 | 1.3.1 | [GHSA-82w8-qh3p-5jfq](https://github.com/advisories/GHSA-82w8-qh3p-5jfq) `request.form()` 对 `application/x-www-form-urlencoded` 的体积限制可能不生效。另一条高危修复点是 1.1.0，描述的是 Windows 上的 UNC 路径 |
| 监控 | langsmith | 0.3.45 | 传递（langchain 系列） | 否 | 2 | 0.8.18 | [GHSA-f4xh-w4cj-qxq8](https://github.com/advisories/GHSA-f4xh-w4cj-qxq8) `TracingMiddleware` 可读取服务端文件 |
| 监控 | anyio | 4.9.0 | 传递（httpx、mcp、starlette） | 否 | 严重 1 | 4.14.2 | [GHSA-82r6-8w77-94w6](https://github.com/advisories/GHSA-82r6-8w77-94w6) `TLSStream` 仍按 IDNA 2003 编码主机名 |
| 监控 | orjson | 3.10.18 | 传递（langsmith） | 否 | 2，另有严重 1 | 3.11.6 只盖住原有递归上限高危 | [GHSA-hx9q-6w63-j58v](https://github.com/advisories/GHSA-hx9q-6w63-j58v) 深层嵌套 JSON 没有递归上限。已审定的 GHSA 写明 3.11.6；同 CVE 的 PYSEC 写成 3.11.5，这里取 GHSA。另有 1 条严重、1 条高、1 条中没有修复版本，见优先处理第 8 节 |
| 监控 | langchain-core | 0.3.86 | `aidev` 直接依赖 | 是 | 1 | 1.2.22 | [GHSA-qh6h-p6c9-ff54](https://github.com/advisories/GHSA-qh6h-p6c9-ff54) 旧的 `load_prompt` 路径。0.3 线上没有修复版本 |
| 监控 | docutils | 0.20.1 | 传递（apigw-manager） | 否 | 1 | 0.23.1 | [GHSA-c3cf-rq9c-2hg9](https://github.com/advisories/GHSA-c3cf-rq9c-2hg9) LaTeX writer 的 TeX 注入。另有中危修复点相同，见优先处理第 9 节 |

`mcp`、`python-multipart`、`starlette`、`langsmith`、`orjson`、`aiohttp` 都挂在监控默认组 `aidev` 带入的链路上。不用这组 AI 能力时，它们仍然会按当前 Dockerfile 装进监控镜像。

## 中危与低危

这些包的最高等级是中或低，且会进生产安装集。

| 包 | 锁定版本 | 直接引用 | 说明 |
| --- | --- | --- | --- |
| requests | 2.32.5（三个组件一致） | 是 | [CVE-2026-25645](https://osv.dev/vulnerability/CVE-2026-25645)，修复版本 2.33.0。`extract_zipped_paths()` 使用可预测的临时文件名 |
| opentelemetry-api | 监控 1.25.0，日志 1.24.0 | 是 | 修复版本 1.45.2。1.45.1 只盖住 tracestate；traceparent 解析那条中危要到 1.45.2。监控已从 1.11.1 升到 1.25.0，这两条仍在 |
| python-dotenv | 监控 0.21.1 | 是 | 修复版本 1.2.2。`set_key` 在跨设备回退时可能跟随符号链接。监控 `manage.py` 直接导入。基础库锁的是 1.2.2，这条中危不再命中基础库 |
| markdown | 日志 3.3 | 是 | 修复版本 3.8.1，未捕获异常。日志数据总线常量模块直接导入 |
| langchain-text-splitters | 监控 0.3.11 | 否 | 修复版本 1.1.2，从 URL 拉 HTML 时的重定向。属 aidev 直接依赖 |
| marshmallow | 监控 3.26.1 | 否 | 修复版本 3.26.2，`Schema.load(many=...)` 的拒绝服务。由 environs / dataclasses-json 引入 |
| idna | 监控 3.10，基础库 3.11 | 否 | 修复版本 3.15。requests、httpx、yarl 会用到 |
| h2 / hpack | 监控 4.2.0 / 4.1.0 | 否 | 修复版本 4.4.1 / 4.2.0。由 grpclib 引入。4.3.0 只盖住其中一条中危 |
| setuptools | 监控 79.0.1，日志 80.9.0，基础库 82.0.1 | 否 | 代表修复版本 83.0.0，描述的是 sdist 清单绕过，运行中的服务收益有限。另有一条低危要到 84.1.0，描述的是 Windows 路径 |
| werkzeug | 监控 3.1.3 | 否 | 由 aidev-agent、blueapps 引入。代表项是 Windows 设备名路径，当前公告要到 3.1.9 |
| pygments | 监控 2.19.1 | 否 | 低。正则表达式拒绝服务，修复版本 2.20.0 |
| langchain-openai | 监控 0.3.35 | 是（`ai_agent`） | 低。图片 token 计数的 SSRF 防护可被绕过，修复版本 1.1.14 |

## 未进入生产镜像

这些高危包在锁定结果里，但当前生产安装命令不会装它们。

| 包 | 版本 | 位置 | 说明 |
| --- | --- | --- | --- |
| virtualenv | 15.2 | 日志 `requirements_dev.txt` | 10 条高。盖住这 10 条的版本是 21.14.9。另有中危 [GHSA-597g-3phw-6986](https://github.com/advisories/GHSA-597g-3phw-6986)（CVE-2026-22702），修复版本 20.36.1 |
| virtualenv | 20.30.0 / 21.2.0 | 监控与基础库的开发依赖传递 | 各 10 条高，同样要到 21.14.9。20.30.0 另有中危 CVE-2026-22702，修复版本 20.36.1。CVE-2026-113713 的已审核范围只有 21.14.8 和 21.14.9，这三个版本都不计入。只影响本机或 CI 创建虚拟环境 |
| filelock | 基础库 3.25.1；监控开发锁 3.18.0 | 开发依赖传递（virtualenv；基础库还有 python-discovery） | 3.25.1 仍是 1 条高，修复 4.2.1，现为 1 高 / 10 中 / 25 低。3.18.0 现为 8 中 / 23 低，最高仍是中。已命中的中危和低危，除 CVE-2026-144405 修到 4.2.12 外，都要到 4.3.0。另有 4 条当前版本不计入：3 条从 4.2.1 引入，1 条从 4.2.12 引入，修复都是 4.3.0。业务代码没有导入 |
| pytest | 基础库 7.0.1，监控 8.3.4 | 直接开发依赖 | 中，修复版本 9.0.3 |

## 抽查后未命中公告的包

同一次查询中，下面这些直接依赖没有未撤回的 OSV 记录：

- Jinja2 **3.1.6**
- PyYAML **6.0.1**（监控、基础库）与 **6.0.2**（日志）
- Gunicorn **23.0.0**
- Redis **4.6.0**、Celery **5.4.0**、Elasticsearch **7.17.12**
- PyJWT **2.15.1**、sqlparse **0.6.1**
- 日志侧 urllib3 **2.8.0**
- 监控镜像里的 openai **2.38.0**、uuid-utils **0.19.0**、tiktoken **0.9.0**、promql-parser **0.12.0**、ijson **3.6.0**
- 日志钉死的 tiktoken **0.11.0**

没有记录只说明扫描当日的公开库没有匹配项，不表示这些包没有其他风险。

## 建议的处理顺序

1. 把日志 Django 从 4.2.22 升到不低于 4.2.30，并复扫。这是当前唯一落在严重 SQL 注入修复点之前的业务框架版本。2026-12-12 新增的严重 SQL 注入只覆盖 5.2、6.0 和 6.1，修复点是 5.2.20、6.0.11 和 6.1.4，不改变这个 4.2 目标。2026-12-17 新增的 6 条中低危把范围写成 `< 5.2.18` 或 `< 5.2.19`，4.2.30 仍落在里面；离开该范围要到 5.2.19、6.0.10 或 6.1.3。公告正文写明 4.2 没有评估。2026-12-18 就地更新的 GHSA-8rmj-xgq5-w9qm 只覆盖 5.2、6.0 和 6.1，修复点是 5.2.17、6.0.8 和 6.1，同样不改变这个 4.2 目标。
2. 把监控镜像的 Django 从 4.2.27 升到不低于 4.2.30。4.2.27 仍低于 CVE-2026-1207 和 CVE-2026-1287 的 4.2.28。基础库锁文件里的 4.2.29 也低于 4.2.30。GeoDjango 那条在 OSV 里没有 4.2 修复版本，当前代码未使用 GeoDjango。2026-12-17 那 6 条同样没有 4.2 修复版本，其中两条也是 GeoDjango。监控链路详情会直接调用 `parse_header_parameters()`。2026-12-18 就地更新的 GHSA-8rmj-xgq5-w9qm 不打这三条 4.2 版本。
3. 把监控镜像的 certifi 升到不低于 2026.10.18。基础库锁文件里的 2026.2.25 也低于该版本。
4. 评估 Pillow 11.2.1 升到 13.0.0，并放宽基础库的 `pillow<11.3`。水印路径本身不解码外部图片，但生产镜像装的是带多条严重内存缺陷的版本，日志代码还在导入一个未声明的 `PIL`。升到 13.0.0 可以盖住现有严重项；2026-12-22 新增的 ImageMath 中危把 `last_affected` 写成 13.0.0，当前最新发行版仍落入。业务代码没有调用 `ImageMath`。
5. 监控镜像里的 orjson 3.10.18 现有 1 条严重、2 条高、1 条中。原有高危的修复版本是 3.11.6。另外 3 条的范围一直到当前最新的 3.13.0，OSV 没有修复版本，公告写明上游尚未修复。升到 3.11.6 或 3.13.0 盖不住这 3 条；升到 3.13.0 还会新命中只覆盖 3.12.0 和 3.13.0 的高危 GHSA-gxwc-9pfr-x84p。业务代码没有直接导入，调用发生在 langsmith。披露建议在上游修复前改用标准库 json 或 pydantic_core。
6. 把日志的 `langchain-core` 升到不低于 0.3.85，`langchain` 升到不低于 0.3.30。监控镜像的 langchain-core 已是 0.3.86，严重项和 0.3 线上的反序列化高危已经离开；`load_prompt` 高危在 0.3 上没有修复版本。若继续把 `aidev` 装进监控镜像，将 `aiohttp` 升到不低于 3.14.4，`langsmith` 升到不低于 0.8.18，`starlette` 升到不低于 1.3.1，`mcp` 升到不低于 1.30.0，并连带看 python-multipart。mcp 1.27.1 仍低于 1.27.2。
7. 把监控与基础库的 urllib3 从 1.26.20 升到不低于 2.8.0，先确认 Elasticsearch 5/6 客户端是否还能工作。日志已经在 2.8.0，且这次没有公告。
8. 将 ujson 升到不低于 5.12.1 以盖住高危；中危要到 5.13.0。监控启动时用它替换了 `json` 的读写函数。ultrajson 那条低危公告没有进入当前 ujson 发行版的查询结果。
9. 日志的 mistune 可升到不低于 3.3.4。监控的 `mistune<3` 会挡住这个版本，需要和 `django-versionlog` 一起看。当前日志只解析部署目录里的版本说明。
10. 监控镜像里的 docutils 0.20.1 可升到不低于 0.23.1。它由 apigw-manager 带入，业务代码没有直接导入。日志传递依赖没有锁文件，需要单独核对该环境实际安装的版本。
11. djangorestframework、kafka-python、dnspython（2.9.2）、msgpack（1.2.3）、cryptography、protobuf 的修复版本跨度较大，适合单独排期。基础库的 `djangorestframework<3.16.0` 会挡住对应修复版本。
12. 开发依赖里的 filelock 不进生产镜像。3.25.1 的高危仍在 4.2.1 修复，但已命中的中危和低危要到 4.3.0。只升到 4.2.1 盖不住它们，还会新命中从 4.2.1 引入的 3 条公告；从 4.2.12 引入的低危要到那个版本才命中，修复点同样是 4.3.0。业务代码没有导入 filelock。
13. 构建镜像里的 uv 不在 Python 锁文件中。若镜像标签仍停在 0.13.4 之前，把它升到不低于 0.13.4。PyPI 当前发行版是 0.14.0，未撤回的 uv 公告都打不到这个版本。Dockerfile 现在写的是 `ghcr.io/astral-sh/uv:latest`，本次没有解析镜像摘要。

## 局限

- 日志的传递依赖没有锁文件，不在本次版本范围内。日志代码导入了 `PIL`，但 requirements 没有钉 Pillow。日志钉的 `apigw-manager==4.1.0` 是否带入受影响的 docutils，本次没有锁文件可核对。
- `bkmonitor/support-files/bkai/package/skills/bk-monitor-data-fetcher/requirements.txt` 只写了 `requests` 和 `PyYAML` 的范围，没有钉版本，不在这次精确版本查询里。其中脚本直接导入 requests。同目录下的 `mcp` 是这个脚本的别名，不是 PyPI 上的 `mcp` 包。
- OSV 对 mistune 两条高危的范围是 `< 3.3.4`。公告正文讲的是 3.x 解析器，0.8.4 是否包含同一段实现，范围本身没有分开写。
- mistune 的 CVE-2026-44898、CVE-2026-44899：已审核 GHSA 只覆盖 3.2.0，修复 3.2.1。PYSEC 从 0 起，因此查询会命中 0.8.4 和 3.0.2。按已审核 GHSA 的范围，这两个锁定版本不计入这两条中危。
- cryptography 的 CVE-2026-69248：已审核 GHSA 从 45.0.0 修到 49.0.0，基础库 46.0.5 命中，等级为中。同 CVE 的 PYSEC 把引入版本写成 0，因此查询也会命中监控 44.0.2。按已审核 GHSA 的范围，监控 44.0.2 不计入这条。基础库 46.0.5 另有中危 CVE-2026-39892，修复版本 46.0.7。
- virtualenv 的 CVE-2026-113713：已审核 GHSA 只覆盖 21.14.8 和 21.14.9，修复 21.14.10。PYSEC 从 20.0.6 起，因此查询会命中 20.30.0 和 21.2.0。按已审核 GHSA 的范围，当前三个锁定版本都不计入。15.2 和 20.30.0 另有中危 CVE-2026-22702，修复版本 20.36.1。
- orjson 的 CVE-2026-120506、CVE-2026-111182、CVE-2026-111189：2026-12-22 进入全量包的已审核 GHSA 分别定为严重、高、中。范围写到 `last_affected` 3.13.0，没有 `fixed` 事件。CVE-2026-111186 只覆盖 orjson 3.12.0 和 3.13.0，监控锁定的 3.10.18 不计入。
- Pillow 的 CVE-2026-137940：已审核等级为中，范围写到 `last_affected` 13.0.0，没有 `fixed` 事件。当前最新发行版 13.0.0 的实时查询仍返回这一条。撤回的重复公告 GHSA-fmhg-jj2c-g77v 不计入。
- GHSA-8g3h-c45c-7pg3 的发行版名称是 ultrajson，修复 6.0.0。对 ujson 5.7.0 和 5.9.0 的实时查询没有返回这一条。撤回的重复公告 GHSA-2rgv-xv42-4wpf 不计入。
- 2026-12-12 新增的 10 条 Django 公告，已审核范围从 5.2、6.0 或 6.1 起。日志 4.2.22、监控 4.2.27、基础库 4.2.29 不计入。其中 CVE-2026-132092 为严重，修复版本是 5.2.20、6.0.11 和 6.1.4。
- 2026-12-17 新增的 6 条 Django 公告，已审核范围是 `< 5.2.18` 或 `< 5.2.19`，外加 6.0 与 6.1 的各自区间。三条 4.2 锁定版本都计入。公告正文写明这些问题发现于 5.2、6.0 和 6.1，4.2 等更早系列没有评估、可能受影响，并且没有 4.2 修复版本。
- 2026-12-18 就地更新的 Django GHSA-8rmj-xgq5-w9qm / CVE-2026-15920，已审核范围从 5.2、6.0 或 6.1a1 起，修复版本是 5.2.17、6.0.8 和 6.1。日志 4.2.22、监控 4.2.27、基础库 4.2.29 不计入。
- 导入扫描覆盖不到完全动态的导入。已经核对过的直接引用在上文点了文件。
- `bkai-otel-hermes` 与 `bkai-hermes-core` 只在构建参数 `AI_AGENT_HERMES_ENABLED=true` 时安装。Dockerfile 的默认参数是 `bkai-hermes-core==0.8.2.dev1` 和 `bkai-otel-hermes==1.3.0`。它们不在锁文件里，本次全量包没有对应公告。业务代码在 `direct_diagnosis.py`、`direct_trace.py` 和 `hermes_executor.py` 里导入 `bkai_otel_hermes`。hermes-agent 的低危 GHSA-xq87-v97r-jw5g 不是这两个发行版。
- uv 只出现在监控和日志 Dockerfile 的 `ghcr.io/astral-sh/uv:latest`，没有进入 432 个锁定发行版。本次没有拉取该镜像，不能确认标签指向的版本。PyPI 当前发行版 0.14.0 已经高于 [GHSA-hq85-5cpj-mr62](https://github.com/advisories/GHSA-hq85-5cpj-mr62) 的修复版本 0.13.4，也高于其余未撤回 uv 公告的修复版本。该严重公告本次没有再被修改。
