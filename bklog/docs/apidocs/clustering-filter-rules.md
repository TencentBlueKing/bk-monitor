# 日志聚类过滤规则

首次接入、编辑配置、接入预览使用相同的操作符。接入和编辑请求的 `filter_rules` 使用
`fields_name`、`op`、`value`、`logic_operator`，预览请求的 `addition` 对应使用
`field`、`operator`、`value`、`condition`。连接符为 `and` 或 `or`，优先计算 `and`。

| `op` | `value` |
| --- | --- |
| `=`、`!=`、`contains`、`not contains`、`starts_with`、`not_starts_with`、`ends_with`、`not_ends_with` | 字符串或字符串数组 |
| `exists`、`not_exists` | 省略或传空数组。字段缺失和 JSON `null` 视为不存在。空字符串、零和布尔值均视为存在。 |
| `is_true`、`is_false` | 省略或传空数组。仅匹配 JSON 布尔值。 |
| `>`、`>=`、`<`、`<=` | 一个十进制数字字符串。按数值比较，支持十进制指数写法。V3 DataFlow 使用 `DECIMAL(38, 18)`。 |
| `wildcard`、`not_wildcard` | 字符串或字符串数组。按整串区分大小写匹配，`*` 匹配任意长度，`?` 匹配一个字符，反斜杠转义后一个字符。 |

负向条件可以传 `match_missing`。值为 `true` 时，缺失字段或 JSON `null` 也通过该条件。值为
`false` 时，仅当字段存在且满足比较才通过。省略时，嵌套字段上的旧负向条件沿用 V3 的缺失值处理，
普通字段和 `not_wildcard` 默认要求字段存在。空字符串按实际内容参与匹配。

例如，以下规则保留 `meta.category` 缺失或不为 `skip` 的记录，同时要求 `state` 为
`ready`。

```json
[
  {"fields_name": "state", "op": "=", "value": ["ready"]},
  {"fields_name": "meta.category", "op": "!=", "value": ["skip"], "logic_operator": "and", "match_missing": true}
]
```

接入预览基于检索索引中的字段和类型，实时过滤基于 Databus 清洗后的记录。ES 字段映射和分词设置
可能影响预览结果。新增操作符与嵌套缺失值条件需要在支持该协议的 BKBase 上下发。
