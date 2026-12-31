
## ListBCSCluster

获取集群列表

### 请求方法

GET

### 请求 url

rest/v2/k8s/resources/list_bcs_cluster/

### 请求参数

| 字段      | 类型 | 必选 | 描述    |
|-----------|------|-----|-------|
| bk_biz_id | int  | 是   | 业务 id |

### 请求示例

```json
{ "bk_biz_id": 2 }
```

### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": [{ "id": "BCS-K8S-00000", "name": "蓝鲸7.0(BCS-K8S-00000)" }]
}
```

## WorkloadOverview

获取左侧工作负载列表的视图预览，展示不同类型的统计数量。
按照 `["Deployments","StatefulSets","DaemonSets","Jobs","CronJobs"]` 的顺序返回

### 请求方法

GET

### 请求 url

rest/v2/k8s/resources/workload_overview/

### 请求参数

| 字段           | 类型 | 必选 | 描述               |
|----------------|------|-----|------------------|
| bk_biz_id      | int  | 是   | 业务 ID            |
| bcs_cluster_id | str  | 是   | 集群 ID            |
| namespace      | str  | 否   | 命名空间           |
| query_string   | str  | 否   | workload_name 过滤 |

### 示例

#### 1. 查询集群下所有的 workload

当 `namespace` 和 `query_string` 不传时，返回该业务 - 集群下所有的 workload 的类型以及对应的数量

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000"
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": [
    ["Deployments", 9],
    ["StatefulSets", 10],
    ["DaemonSets", 20],
    ["Jobs", 3],
    ["CronJobs", 5]
  ]
}
```

#### 2. 查询不到数据

当查询不到数据时，会按照顺序默认返回 0

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "namespace": "other"
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": [
    ["Deployments", 0],
    ["StatefulSets", 0],
    ["DaemonSets", 0],
    ["Jobs", 0],
    ["CronJobs", 0]
  ]
}
```

## NamespaceWorkloadOverview

获取负载列表的视图预览，展示不同 namespace、类型的统计数量。
按照 `["Deployments","StatefulSets","DaemonSets","Jobs","CronJobs"]` 的顺序返回

### 请求方法

POST

### 请求 url

rest/v2/k8s/resources/namespace_workload_overview/

### 请求参数

| 字段             | 类型  | 必选 | 描述                         |
|----------------|-----|----|----------------------------|
| bk_biz_id      | int | 是  | 业务 ID                      |
| bcs_cluster_id | str | 是  | 集群 ID                      |
| query_string   | str | 否  | workload_name、namespace 过滤 |
| page_size      | int | 否  | 分页数量, 默认为 5                |
| page           | int | 否  | 页数，默认为 1                   |


### 示例

#### 1. 查询集群下所有的 workload

当 `query_string` 不传时，返回该业务 - 集群下，按 namespace 划分的所有的 workload 的类型以及对应的数量。

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000"
}
```

##### 响应示例

```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": {
        "count": 73,
        "items": [
            {
                "bk_biz_id": 2,
                "bcs_cluster_id": "BCS-K8S-00000",
                "namespace": "aiops-default",
                "query_from": "namespace",
                "workload_overview": [
                    ["Deployment",  46],
                    ["StatefulSet", 0],
                    ["DaemonSet", 0],
                    ["Job", 0],
                    ["CronJob", 0]
                ],
                "workload_count": 46
            }
        ],
        "workload_count": 1332
    }
}
```

* query_from：当值为 `namespace` 时，表示检索仅命中到 `namespace` 层，此时虽然 workload 有统计数量，但下拉 `Deployment` 等类型时是没有数据的。

#### 2. 查询不到数据

当查询不到数据时，返回空列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "query_string": "other"
}
```

##### 响应示例

```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": {
        "count": 0,
        "items": [],
        "workload_count": 0
    }
}
```


## ScenarioMetricList

获取指定场景的指标列表

### 请求方法

GET

### 请求 url

rest/v2/k8s/resources/scenario_metric_list/

### 请求参数

| 字段     | 类型 | 必选 | 描述                                         |
|----------|------|-----|--------------------------------------------|
| scenario | str  | 是   | 接入场景。可选值为：["performance", "network"] |

### 请求示例

```json
{
  "scenario": "performance"
}
```

### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": [
    {
      "id": "CPU",
      "name": "CPU",
      "children": [
        { "id": "container_cpu_usage_seconds_total", "name": "CPU使用量" },
        { "id": "kube_pod_cpu_requests_ratio", "name": "CPU request使用率" },
        { "id": "kube_pod_cpu_limits_ratio", "name": "CPU limit使用率" }
      ]
    },
    {
      "id": "memory",
      "name": "内存",
      "children": [
        { "id": "container_memory_rss", "name": "内存使用量(rss)" },
        {
          "id": "kube_pod_memory_requests_ratio",
          "name": "内存 request使用率"
        },
        { "id": "kube_pod_memory_limits_ratio", "name": "内存 limit使用率" }
      ]
    }
  ]
}
```

## ListK8SResources

获取 k8s 集群资源列表

### 请求方法

POST

### 请求 url

rest/v2/k8s/resources/list_resources/

### 请求参数

| 字段           | 类型   | 必选 | 描述                                                                                    |
|----------------|--------|-----|---------------------------------------------------------------------------------------|
| bk_biz_id      | id     | 是   | 业务 id                                                                                 |
| bcs_cluster_id | string | 是   | 集群 id                                                                                 |
| resource_type  | string | 是   | 资源类型, 可选值为 "pod", "workload", "namespace", "container", "ingress", "service"    |
| query_string   | string | 否   | 名字过滤                                                                                |
| filter_dict    | dict   | 否   | 精确过滤                                                                                |
| start_time     | int    | 是   | 开始时间                                                                                |
| end_time       | int    | 是   | 结束时间                                                                                |
| sernario       | str    | 是   | 场景，可选值为 "performance", "network"                                                  |
| with_history   | bool   | 否   | 历史出现过的资源, 默认为 False                                                          |
| page_size      | int    | 否   | 分页数量, 默认为 5                                                                      |
| page           | int    | 否   | 页数，默认为 1                                                                           |
| page_type      | str    | 否   | 分页类型, 可选值为: "scrolling"(滚动分页), "traditional"(传统分页), 默认为"traditional" |
| order_by       | str    | 否   | 排序, 默认为"desc", \["desc", "asc"\]                                                   |
| method         | str    | 否   | 聚合方法, 默认"sum", \["max", "avg", "min", "sum", "count"\]                            |
| column         | str    | 否   | [指标名](#column), 默认为"container_cpu_usage_seconds_total"                            |
| count_mode     | str    | 否   | 默认 `total` 返回 `count`，`has_more` 返回是否还有下一页，`none` 只取列表 |
| include_sort_values | bool | 否 | 是否请求排序列的值，默认为 False |

`count_mode` 和 `include_sort_values` 仅在 `with_history=true` 时生效。滚动列表优先读取布尔值 `has_more`，缺少时使用 `count`。
排序列覆盖整页且数据完整时可返回 `sort_values`，格式与 `resource_trend` 相同。未返回或资源不匹配时，仍通过趋势接口取值。

排序列和趋势列按资源分别从最近 3 个完整分钟中选取最新有效点，保留原时间戳和零值。
这 3 个分钟均无有效值时显示为空，更早的数据仍可参与列表排序。选择的时间范围不足 1 分钟时，仅在原始结束时间求值。
`max`、`min`、`avg` 的窗口聚合保留原时间范围和取整规则，3 分钟仅限制返回结果的求值时刻。

资源列表按命名空间区分同名资源。滚动列表和图表在最新态查询中先取最近 10 分钟，当前资源够用且分页状态已知时直接返回。
需要补查时，从近到远按最多 24 小时一段默认串行查询，段间不重复分钟。只缺下一页的判断依据时，找到额外资源即停止。
如果展示行不足，需跨段比较历史值。要求总数时也保留完整查询范围。趋势按命名空间合并同类资源，每批最多包含 20 个指标选择器。

网络列表按命名空间聚合，使用 `sum` 和 `has_more` 按收发字节数、包数或错误数排序时，若最近 10 分钟和首个历史日段的有效命名空间相同、数量不超过 20 个且不足展示行数，对剩余 2 至 30 天的历史区间做一次额外探测，判断是否有其他命名空间的原始样本。
仅跳过来源表一致且明确没有其他样本的日段。其余日段按原始分钟 TopK 补查，排除条件不参与排名。探测失败或结果不完整时仍按原逻辑补查。

指标视图的命名空间首屏（`scrolling`、`none`）也可探测上述网络列和 CPU 使用量（首屏图表名单请求未传 `method` 时默认 `sum`）。`has_more` 探测仍仅限 `sum` 且要求短窗与首日集合一致；首屏 `none` 下 `sum` 和 `count` 支持上述网络列与 CPU 使用量，`max`/`min`/`avg` 支持上述网络列（CPU 的 `max`/`min`/`avg` 为全窗口单次聚合查询，保留原路径不拆分）。首屏排除集合取短窗与首日有效 namespace 的并集，要求两批均未被 TopK 截断（条数小于 `topk`）、全部为纯 `namespace` 维度且有有效点、并集大小在 1～20 个之间。联邦过滤、服务或 Ingress 关联、来源不明确时保留逐段查询；探测绕过原因、探测耗时与跳过段数会记录到服务日志（`k8s namespace history probe`）。
`K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS` 默认包含 `network` 和 `performance`，设为空列表可关闭图表探测。
`K8S_NAMESPACE_HISTORY_WORKERS` 默认 1。确认下游容量后可设为 2～4，仅并发补查首日之后满足探测门禁的轻量聚合（`sum`/`count`、非联邦及非关联查询）日段，按原顺序惰性补查与合并，窗口内存开销不随时间跨度增长。每个 Web 进程同时仅允许一组并行补查，其他请求串行执行。

#### column

| 值                                          | 描述                    |
|---------------------------------------------|-----------------------|
| container_cpu_usage_seconds_total           | CPU使用量               |
| kube_pod_cpu_requests_ratio                 | CPU request使用率       |
| kube_pod_cpu_limits_ratio                   | CPU limit使用率         |
| container_memory_working_set_bytes          | 内存使用量(Working Set) |
| kube_pod_memory_requests_ratio              | 内存 request使用率      |
| kube_pod_memory_limits_ratio                | 内存 limit使用率        |
| container_cpu_cfs_throttled_ratio           | CPU 限流占比            |
| container_network_transmit_bytes_total      | 网络出带宽              |
| container_network_receive_bytes_total       | 网络入带宽              |
| nw_container_network_transmit_bytes_total   | 网络出带宽              |
| nw_container_network_receive_bytes_total    | 网络入带宽              |
| nw_container_network_receive_errors_ratio   | 网络入丢包率            |
| nw_container_network_transmit_errors_ratio  | 网络出丢包率            |
| nw_container_network_transmit_errors_total  | 网络出丢包量            |
| nw_container_network_receive_errors_total   | 网络入丢包量            |
| nw_container_network_receive_packets_total  | 网络入包量              |
| nw_container_network_transmit_packets_total | 网络出包量              |

### 示例

#### 1.1. 获取所有 pod 的资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "pod",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance"
}
```

##### 响应示例

默认返回 5 条内容

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 163,
    "items": [
      {
        "pod": "pod-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "pod": "pod-2",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "pod": "pod-3",
        "namespace": "default",
        "workload": "Deployment:workload-2"
      },
      {
        "pod": "pod-4",
        "namespace": "default",
        "workload": "Deployment:workload-2"
      },
      {
        "pod": "pod-5",
        "namespace": "default",
        "workload": "Deployment:workload-3"
      }
    ]
  }
}
```

#### 1.2. Pod 列表中 “点击加载更多”

实际采用滚动分页的方式对剩下的数据进行请求，比如每次都刷新 20 条数据，则每次滚动只需 page + 1 即可

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "pod",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance",
  "page_size": 20,
  "page": 2,
  "page_type": "scrolling"
}
```

##### 响应示例

返回从第一页的第一条到第二页的 20 条，共 40 条数据

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 163,
    "items": [
      {
        "pod": "pod-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      // 省略 38 条
      {
        "pod": "pod-5",
        "namespace": "default",
        "workload": "Deployment:workload-3"
      }
    ]
  }
}
```

#### 1.3. 查询包含历史数据的 pod 列表

设置 `with_history` 为 `true` 时将返回所有的 pod 资源， 此时，`page_size`,`page`,`page_type` 将不可用

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "pod",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance",
  "with_history": true
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 188,
    "items": [
      {
        "pod": "pod-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      // 省略 186 条
      {
        "pod": "pod-5",
        "namespace": "default",
        "workload": "Deployment:workload-3"
      }
    ]
  }
}
```

#### 2.1. 获取所有 workload 的资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "workload",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance"
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 30,
    "items": [
      {
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "namespace": "demo",
        "workload": "Deployment:workload-1"
      },
      {
        "namespace": "demo",
        "workload": "Deployment:workload-2"
      }
      // ...
    ]
  }
}
```

#### 2.2. 获取指定 namespace 下的 workload 资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "workload",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance",
  "filter_dict": {
    "namespace": "default"
  }
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 2,
    "items": [
      {
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "namespace": "default",
        "workload": "Deployment:workload-2"
      }
    ]
  }
}
```

#### 2.3. 获取 workload 指定某一个类型的的列表

##### 请求示例

在 `filter_dict["workload"]` 中采用 `<type>:` 可以查询指定类型的列表

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "workload",
  "start_time": 1733894974,
  "end_time": 1733898574,
  "scenario": "performance",
  "filter_dict": {
    "workload": "Deployment:"
  }
}

```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 554,
    "items": [
      {
        "namespace": "bkbase",
        "workload": "Deployment:bkbase-flinksql-batch"
      },
      {
        "namespace": "bkapp-qywx-open-plugin-stag",
        "workload": "Deployment:bkapp-qywx-open-plugin-stag--web"
      },
      {
        "namespace": "bkbase",
        "workload": "Deployment:bkbase-authapi-celeryworker"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-dbm-hadb-api"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-cmdb-toposerver"
      }
    ]
  }
}

```

#### 2.4. 通过指定 wrokload_type 和 query_string 获取 workload 资源

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "workload",
  "start_time": 1733894974,
  "end_time": 1733898574,
  "scenario": "performance",
  "query_string": "monitor",
  "filter_dict": {
    "workload": "Deployment:"
  }
}

```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 50,
    "items": [
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-alarm-webhook-action-worker"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-web-worker-resource"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-grafana"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-web-query-api"
      },
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-ingester"
      }
    ]
  }
}

```

#### 2.5. 通过指定 workload_type 和 workload_name 获取 workload 资源

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "workload",
  "start_time": 1733894974,
  "end_time": 1733898574,
  "scenario": "performance",
  "filter_dict": { "workload": "Deployment:bk-monitor-grafana" }
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 1,
    "items": [
      {
        "namespace": "blueking",
        "workload": "Deployment:bk-monitor-grafana"
      }
    ]
  }
}

```

#### 3.1. 获取所有 namespace 的资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "namespace",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance"
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 18,
    "items": [
      {
        "bk_biz_id": 2,
        "bcs_cluster_id": "BCS-K8S-00000",
        "namespace": "default"
      },
      {
        "bk_biz_id": 2,
        "bcs_cluster_id": "BCS-K8S-00000",
        "namespace": "demo"
      }
      // ...
    ]
  }
}
```

#### 4.1. 获取所有 container 的资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "container",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance"
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 23,
    "items": [
      {
        "pod": "pod-1",
        "container": "container-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "pod": "pod-2",
        "container": "container-2",
        "namespace": "demo",
        "workload": "Deployment:wrokload-2"
      } // ...
    ]
  }
}
```

#### 4.2. 获取指定 namespace 下的 container 资源列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "container",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance",
  "filter_dict": {
    "namespace": "default"
  }
}
```

##### 响应示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 2,
    "items": [
      {
        "pod": "pod-1",
        "container": "container-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      },
      {
        "pod": "pod-2",
        "container": "container-2",
        "namespace": "default",
        "workload": "Deployment:wrokload-2"
      } // ...
    ]
  }
}
```

#### 5.1. （暂未实现，文档需更改）获取资源类型为 node 的列表

##### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "resource_type": "node",
  "start_time": 1732240257,
  "end_time": 1732243857,
  "sernario": "performance"
}
```

##### 返回示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "count": 14,
    "items": [
      {
        "pod": "pod-1",
        "container": "container-1",
        "namespace": "default",
        "workload": "Deployment:workload-1"
      } // ...
    ]
  }
}
```

## GetResourceDetail

获取资源详情

### 请求方法

GET

### 请求 url

rest/v2/k8s/resources/get_resource_detail

### 请求参数

| 字段           | 类型 | 必填 | 描述                                                     |
|----------------|------|-----|--------------------------------------------------------|
| bcs_cluster_id | str  | 是   | 集群 id                                                  |
| bk_biz_id      | int  | 是   | 业务 id                                                  |
| namespace      | str  | 是   | 命名空间                                                 |
| resource_type  | str  | 是   | 资源类型，可选值为 "pod","workload","container","cluster"           |
| pod_name       | str  | 否   | pod 名称，当 resource_type 为 "pod" \| "container" 时必填 |
| container_name | str  | 否   | 容器名称，当 resource_type 为 "container" 时必填          |
| workload_name  | str  | 否   | 工作负载名称， 当 resource_type 为 "workload" 时必填      |
| workload_type  | str  | 否   | 工作负载类型， 当 resource_type 为 "workload" 时必填      |

### 请求示例

```json
{
  "bk_biz_id": 2,
  "bcs_cluster_id": "BCS-K8S-00000",
  "namespace": "bkmonitor",
  "resource_type": "pod",
  "pod_name": "工作负载名称"
}
```

### 响应示例

和 `rest/v2/scene_view/get_kubernetes_workload/`, `rest/v2/scene_view/get_kubernetes_pod`, `rest/v2/scene_view/get_kubernetes_container` 接口返回数据格式一致

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": [
    {
      "key": "name",
      "name": "工作负载名称",
      "type": "string",
      "value": "pf-f991b578413c4ce48d7d92d53f2021f9"
    },
    {
      "key": "bcs_cluster_id",
      "name": "集群ID",
      "type": "string",
      "value": "BCS-K8S-00000"
    },
    {
      "key": "bk_cluster_name",
      "name": "集群名称",
      "type": "string",
      "value": ""
    },
    {
      "key": "namespace",
      "name": "NameSpace",
      "type": "string",
      "value": "bkmonitor"
    }
  ]
}
```

## ResourceTrendResource

### 请求方法

POST

### 请求 url

rest/v2/k8s/resources/resource_trend/

### 请求参数

| 字段           | 类型        | 必选 | 描述                                                                            |
|----------------|-------------|-----|-------------------------------------------------------------------------------|
| bk_biz_id      | int         | 是   | 业务 id                                                                         |
| filter_dict    | dict        | 否   | 精确过滤字典                                                                    |
| bcs_cluster_id | str         | 是   | 集群id                                                                          |
| column         | str         | 是   | [指标名](#column)                                                         |
| resource_type  | str         | 是   | 资源类型, \["pod", "workload", "namespace", "container", "ingress", "service"\] |
| method         | str         | 是   | 聚合方法, \["max", "avg", "min", "sum", "count"\]                               |
| resource_list  | List\[str\] | 是   | 资源列表                                                                        |
| start_time     | int         | 是   | 开始时间                                                                        |
| end_time       | int         | 是   | 结束时间                                                                        |
| scenario       | str         | 是   | 接入场景, \["performance", "network"\]                                          |

#### column

| 值                                          | 描述                    |
|---------------------------------------------|-----------------------|
| container_cpu_usage_seconds_total           | CPU使用量               |
| kube_pod_cpu_requests_ratio                 | CPU request使用率       |
| kube_pod_cpu_limits_ratio                   | CPU limit使用率         |
| container_memory_working_set_bytes          | 内存使用量(Working Set) |
| kube_pod_memory_requests_ratio              | 内存 request使用率      |
| kube_pod_memory_limits_ratio                | 内存 limit使用率        |
| container_cpu_cfs_throttled_ratio           | CPU 限流占比            |
| container_network_transmit_bytes_total      | 网络出带宽              |
| container_network_receive_bytes_total       | 网络入带宽              |
| nw_container_network_transmit_bytes_total   | 网络出带宽              |
| nw_container_network_receive_bytes_total    | 网络入带宽              |
| nw_container_network_receive_errors_ratio   | 网络入丢包率            |
| nw_container_network_transmit_errors_ratio  | 网络出丢包率            |
| nw_container_network_transmit_errors_total  | 网络出丢包量            |
| nw_container_network_receive_errors_total   | 网络入丢包量            |
| nw_container_network_receive_packets_total  | 网络入包量              |
| nw_container_network_transmit_packets_total | 网络出包量              |

### 请求示例

```json
{
  "scenario": "performance",
  "bcs_cluster_id": "BCS-K8S-00000",
  "start_time": 1741597068,
  "end_time": 1741600668,
  "filter_dict": {},
  "column": "container_cpu_cfs_throttled_ratio",
  "method": "sum",
  "resource_type": "namespace",
  "resource_list": [
    "aiops-default",
    "bcs-system",
  ],
  "bk_biz_id": 2
}
```

### 响应示例

```json
[
  {
    "resource_name": "aiops-default",
    "container_cpu_cfs_throttled_ratio": {
      "datapoints": [[ 0.002558, 1741600560000 ]],
      "unit": "percentunit",
      "value_title": "CPU 限流占比"
    }
  },
  {
    "resource_name": "bcs-system",
    "container_cpu_cfs_throttled_ratio": {
      "datapoints": [[ 0, 1741600560000 ]],
      "unit": "percentunit",
      "value_title": "CPU 限流占比"
    }
  }
]
```
