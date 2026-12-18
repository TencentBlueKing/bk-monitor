## 功能

在计算平台完成独立 V4 日志聚类迁移、确认 Databus 与 Sink 就绪后，将已生效的替换规则写入日志平台对应索引集的聚类配置。接口使用现有聚类配置行，并同步已有且身份匹配的运行配置。重复导入相同规则返回相同结果。

接口需要已获网关资源授权的应用、通过网关认证的 Django 超管用户，以及该用户对目标索引集的日志检索权限。

## 请求

`POST /clustering_config/{index_set_id}/access/import_log_replacements/`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `index_set_id` | integer | 与路径中的索引集 ID 相同 |
| `bk_biz_id` | integer | 该索引集的聚类配置所属业务 |
| `task_id` | string | 已绑定的 BKFara 聚类任务 ID |
| `generation` | integer | 已绑定的任务代际 |
| `sink` | object | V4 聚类 Sink 的 `namespace` 和 `name` |
| `log_replacements` | array | 已生效的有序规则。每项包含 `method`（`literal` 或 `regex`）、`pattern` 和 `replacement`。允许空列表 |

## 响应

成功时在日志平台标准响应的 `data` 中返回上述字段和已保存的规则。资源身份、源数据、就绪状态或替换规则回读不一致时返回错误，聚类配置不变。
