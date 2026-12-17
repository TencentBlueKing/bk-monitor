### 功能描述

批量创建或更新日志路由配置

### 请求参数

| 字段         | 类型         | 必选 | 描述               |
|------------|------------|----|------------------|
| space_type | str        | 是  | 空间类型             |
| space_id   | str        | 是  | 空间ID             |
| data_label | str        | 是  | 数据标签（允许为空字符串）    |
| table_info | list[dict] | 是  | 结果表信息列表，至少包含1个元素 |

#### table_info 元素字段说明

| 字段                   | 类型         | 必选 | 描述                                                   |
|----------------------|------------|----|------------------------------------------------------|
| table_id             | str        | 是  | 结果表ID                                                |
| cluster_id           | int        | 否  | 存储集群 ID。聚类 ES 路由的选群规则见下文。 |
| follow_origin_storage | bool | 否 | 默认 `false`。聚类 ES 路由传 `true` 时校验路由归属，找不到匹配的聚类 Sink 时返回错误。 |
| index_set            | str        | 否  | 索引集规则                                                |
| source_type          | str        | 否  | 数据源类型                                                |
| bkbase_table_id      | str        | 否  | 计算平台结果表ID（Doris存储时使用）                                |
| origin_table_id      | str        | 否  | 关联实体结果表 ID。新建时必填，普通路由更新时可继承已有关联。聚类 ES 路由的要求见下文。 |
| storage_type         | str        | 否  | 存储类型，可选值：`elasticsearch`、`doris`，默认为 `elasticsearch` |
| is_enable            | bool       | 否  | 是否启用                                                 |
| query_alias_settings | list[dict] | 否  | 查询别名设置列表                                             |

#### 聚类 ES 路由

新建或更新聚类 ES 路由时（`is_enable=true` 或省略），传入 `follow_origin_storage=true` 和 `origin_table_id`，省略 `cluster_id`。Metadata 校验 Sink 已挂接且实体表与当前聚类配置一致。旧请求即使省略 `follow_origin_storage`，已识别的聚类路由也使用实体表当前的 ES 集群。显式传入 `is_enable=false` 停用路由时，跳过上述聚类校验和选群逻辑。

已识别的聚类路由与切群刷新任务共用发布锁。若同一路由正在发布，Metadata 会投递异步刷新任务，任务执行时重新读取最新存储。

| 虚拟表 `table_id` | `origin_table_id` |
|---|---|
| `bklog_index_set_<index_id>_pattern.__default__` | Pattern 表的 `pattern_store.table_id` |
| `bklog_index_set_<index_id>_clustered.__default__` | 默认回写时为源日志表 ID，`append` 模式下为 `result_store.table_id` |

#### table_info.options 元素字段说明

| 字段         | 类型  | 必选 | 描述               |
|------------|-----|----|------------------|
| name       | str | 是  | 选项名称             |
| value      | str | 是  | 选项值              |
| value_type | str | 否  | 值类型，默认为 `dict`   |
| creator    | str | 否  | 创建者，默认为 `system` |

#### table_info.query_alias_settings 元素字段说明

| 字段          | 类型  | 必选 | 描述           |
|-------------|-----|----|--------------|
| field_name  | str | 是  | 需要设置查询别名的字段名 |
| query_alias | str | 是  | 字段的查询别名      |

### 请求参数示例

```json
{
    "bk_tenant_id": "default",
    "space_type": "bkcc",
    "space_id": "2",
    "data_label": "test_label",
    "table_info": [
        {
            "table_id": "2_bklog.test_index_01",
            "cluster_id": 1,
            "index_set": "2_bklog.test_index_01*",
            "source_type": "log",
            "storage_type": "elasticsearch",
            "origin_table_id": "2_bklog.entity_01",
            "is_enable": true,
            "query_alias_settings": [
                {
                    "field_name": "log",
                    "query_alias": "message"
                }
            ]
        },
        {
            "table_id": "2_bklog.test_index_02",
            "cluster_id": 1,
            "index_set": "2_bklog.test_index_02*",
            "source_type": "log",
            "storage_type": "elasticsearch",
            "origin_table_id": "2_bklog.entity_02",
            "is_enable": true
        }
    ]
}
```

### 响应参数

| 字段      | 类型     | 描述     |
|---------|--------|--------|
| result  | bool   | 请求是否成功 |
| code    | int    | 返回的状态码 |
| message | string | 描述信息   |
| data    | null   | 无返回数据  |

### 响应参数示例

```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": null
}
```
