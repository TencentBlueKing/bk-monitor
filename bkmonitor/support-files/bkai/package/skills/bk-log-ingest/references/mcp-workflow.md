# 接入 MCP 编排

采集读写只使用目标监控网关的 `log-collector`；主机目标定位额外使用同环境 CMDB MCP 的四个工具，见 [host-target-resolve.md](host-target-resolve.md)。完整 Server 名称和参数以目标环境工具发现结果为准。鉴权失败时使用宿主认证入口；依赖仍不可用则停止，不跨环境调用。写操作只有用户确认**采集配置表单页**之后才能带 `confirm=true`。新建采集时，用户确认直接下发或下发并清洗后，调用 `fast_create_log_collector`。编辑已有采集时按下方更新流程选择接口。清洗字段列表确认后才写清洗接口。

## 确认表单页

禁止用纯文本清单。三种类型的表单页见 [confirm-forms.md](confirm-forms.md)。

- 主机：配置表单 + 采集目标表 + 日志路径表
- 容器日志：配置表单 + 采集配置范围竖表（一条 config 一张，可含 Container / Node，含路径行）
- 容器标准输出：配置表单 + 采集配置范围竖表（一条 config 一张，仅 Container，无路径行）

Windows Event 未沉淀：用用户已给的原文列出，没给的标「待补充」，先问完再出可确认表单。不要套上面三页。

出表单前先解析存储集群名称，填进「存储集群」。禁止写「公共集群」。主机采集还要先完成目标定位（名称/IP → 内部 ID），定位失败不要出可下发表单。

## 工具

采集读写使用 `log-collector`。不要改用日志查询工具提交采集配置；主机目标是否属于本业务必须通过同环境 CMDB 核实。

| 步骤 | 工具 |
| --- | --- |
| 查已有项 | `list_log_collectors`（查启用项必须 `enabled=true`） |
| 读详情 | 主机、容器和 Windows 采集项（`linux` / `container_*` / `winevent`）用 `get_log_collector`；只有独立索引集（`es` / `bkdata`）用 `get_log_index_set` |
| 选存储集群 | `list_log_storage_clusters` |
| 主机目标定位 | CMDB `CMDB MCP`：`open_list_biz_hosts`、`open_search_biz_inst_topo`、`open_search_dynamic_group`、`open_execute_dynamic_group`。细则见 [host-target-resolve.md](host-target-resolve.md) |
| 下发采集 | `fast_create_log_collector` / `fast_update_log_collector` |
| 修改清洗规则 | `update_log_collector_clean_config`（完整清洗和存储参数） |
| 只改存储 | `update_log_collector_storage`（只传需要修改的存储参数） |
| 看下发状态 | `get_log_collector_status` |
| 拉清洗样例 | 本 MCP **没有** `search_logs`。用 `get_log_collector` 的 `index_set` 确认已创建；用 `get_log_collector_status` 看是否已上报。没有样例则请用户手贴，不要改调其他 MCP（含 CMDB） |

`fast_create_log_collector` 默认直接入库；创建时可指定 `storage_cluster_id`、`retention`、`es_shards` 和 `storage_replies`，不接受清洗规则或上报链路。

## 存储集群

出表单前用 `list_log_storage_clusters` 查本业务可见集群。确认表展示 `storage_display_name`（空则 `storage_cluster_name`），写入用同一条的 `storage_cluster_id`，按 `setup_config` 核对默认值和上限。

- 用户指定名称时匹配可见集群；没有匹配或不能唯一确定就问清。
- 实时日志检索默认优先 `storage_type=elasticsearch`。只有用户明确要求 Doris 或归档分析时才选 `doris`，并说明约 5 分钟的刷盘延迟。没有可选 ES 时不要自动改用 Doris。

## 主机目标定位（出表单前）

仅主机采集。容器日志 / 标准输出不要调 CMDB。

1. 用户给 IP、主机名、模块名、集群名或动态分组名。不要问 ID。
2. 按 [host-target-resolve.md](host-target-resolve.md) 在 `bk_biz_id` 下解析。云区域用主机记录，禁止默认 `0`。
3. 命中 0 条、拓扑不存在、或名称撞车尚未选清：停，不出确认表。
4. 确认表只填名称/IP；把 `target_node_type` + `target_nodes` 留到创建时用。动态拓扑和动态分组不要展开成 IP 再提交。

## 直接下发

用户确认后立刻执行，不要再问：

1. `fast_create_log_collector`（`confirm=true`），一次传入已确认的集群、过期时间、副本和分片。
   - 主机：`environment=linux`，`target_*` + `params.paths`，名称+英文名+`row`/`section`，`data_encoding`，`tail_files`
   - 容器日志：`environment=container`，`bcs_cluster_id` + `configs`（每条含 `collector_type`、`params.paths`、范围选择器）。`label_selector` 即使为空也要带。不要传主机 `target_nodes`
2. 用创建返回的 `collector_config_id` 调 `get_log_collector` 核对清洗和存储；直接入库不需要再写清洗配置。用户明确指定冷热天数时，另用 `update_log_collector_storage` 设置 `allocation_min_days`。
3. `get_log_collector_status` 看到终态再汇报。

编辑已有采集：采集范围（`tail_files`）不要改。先展示变更并等待用户确认。确认后，所有写接口都必须传布尔值 `"confirm": true`，不能传字符串。只改采集用 `fast_update_log_collector`，在已确认的采集参数中加入 `"confirm": true`；容器 `configs` 是整表替换。只改存储集群、保留天数、冷热天数、副本或分片用 `update_log_collector_storage`，无需重传清洗；切换集群前必须在确认表单列出切换后的集群名称、保留天数、冷热分配天数（切集群未显式指定时会归零）、副本和分片（现保留天数若超出目标集群上限，须与用户确认新保留天数后再显式传入）。修改 `etl_params` / `fields` 才用清洗写接口，`table_id` 必须原样带回。所有存储或清洗写入返回后（以及请求超时先调 `get_log_collector` 回读时），不能只看 HTTP 200，也不能只看集群不为 `-1`、保留期非空，必须逐项比对本次确认的目标值（存储核对集群标识、集群类型、保留天数、冷热分配天数、副本、分片；清洗同时核对清洗模式、`etl_params` 与字段列表）；若回读仍是旧值或任一项与目标值不一致（例如 Doris 切 ES 超时后回读仍是原 Doris 集群和原保留期，或改保留期/清洗规则后仍是旧值），必须报告「尚未确认生效」并列出回读值与目标值差异，不要判定成功，也不要盲目重试；遇到 `3600001` 保留字段冲突立即停止并请用户确认冲突改名，禁止按报错逐个删字段重试。

## 下发并清洗

1. 用户确认后立刻按「直接下发」第 1–2 步创建采集（不要等清洗模式或样例）。此时采集已在下发状态，向用户说明。
2. 用户选清洗模式；没选就问，不要默认。
3. 拉样例：优先本采集已上报日志，没有才让用户手贴。规则见 [clean.md](clean.md)。
4. 给出字段清洗结果页（设置表单 + 字段列表表格），再确认。
5. `update_log_collector_clean_config` 一次写入清洗 + 存储。
6. 回读 `get_log_collector`，用回读字段表向用户确认生效值。
