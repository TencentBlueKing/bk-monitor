### 功能描述

用户态导出 AsCode 配置。接口支持个人 `access_token` 及其他网关用户态认证方式，并在后端按本次导出涉及的配置类型对当前用户执行严格的业务 IAM 权限校验。

`POST /user/as_code/export_config/`

### 认证与权限说明

- 必须通过 API 网关用户认证（支持个人 `access_token`，`oauth2PersonalClientEnabled: true`）。
- 目标业务必须属于当前认证用户的租户；若同时传入 `bk_biz_id` 与 `space_uid`，两者必须指向同一空间。
- 业务级 IAM 权限校验（严格 AND 语义；对应 `*_ids` / `dashboard_uids` 传空列表 `[]` 表示跳过该类别）：
  - `rule_ids`、`action_ids`、`assign_group_ids`（任一不为 `[]`）：`view_rule_v2`
  - `notice_group_ids`（不为 `[]`）：`view_notify_team_v2`
  - `recording_rule_ids`（不为 `[]`）：`view_recording_rule_v2`
  - `dashboard_uids`（不为 `[]`）：仪表盘查看权限（`view_dashboard_v2` / `manage_dashboard_v2` / `manage_datasource_v2`，或对所请求仪表盘 / 全量仪表盘具备 `view_single_dashboard` / `edit_single_dashboard`）
  - 若全部类别均传入 `[]`，至少校验业务访问（`view_business_v2`）权限。
  - 若当前用户仅拥有部分资源权限（例如仅拥有策略查看权限），请在请求中将无权限导出的其他类型显式传空列表 `[]`。

### 请求参数

| 字段      | 类型      | 必选 | 描述                            |
|---------|---------|----|-------------------------------|
| bk_biz_id | int | 否  | 业务ID                          |
| space_uid | string | 否 | 空间UID |
| app | string | 否 | 配置分组，默认为None（导出所有分组） |
| action_ids | list[int] | 否 | 处理套餐ID列表，默认为None（导出所有），空列表不导出 |
| rule_ids | list[int] | 否 | 告警策略ID列表，默认为None（导出所有），空列表不导出 |
| recording_rule_ids | list[int] | 否 | 预计算规则ID列表，默认为None（导出所有），空列表不导出 |
| notice_group_ids | list[int] | 否 | 告警组ID列表，默认为None（导出所有），空列表不导出 |
| assign_group_ids | list[int] | 否 | 分派规则组ID列表，默认为None（导出所有），空列表不导出 |
| dashboard_uids | list[string] | 否 | 仪表盘UID列表，默认为None（导出所有），空列表不导出 |
| dashboard_for_external | bool | 否  | 是否以外部导出模式导出grafana仪表盘，默认false |
| lock_filename | bool | 否 | 是否锁定文件名，默认false |
| with_id | bool | 否 | 是否在导出配置中包含ID字段，默认false |

**参数约束：**
- `bk_biz_id` 和 `space_uid` 至少需要提供一个；同时提供时必须匹配同一空间
- 如果只提供 `space_uid`，系统会自动转换为对应的 `bk_biz_id`

### 请求参数示例

```json
{
    "bk_biz_id": 2,
    "app": "as_code",
    "rule_ids": [1, 2, 3],
    "notice_group_ids": [],
    "action_ids": [],
    "assign_group_ids": [],
    "recording_rule_ids": [],
    "dashboard_uids": [],
    "dashboard_for_external": false,
    "lock_filename": false,
    "with_id": false
}
```

### 响应参数

| 字段      | 类型     | 描述       |
|---------|--------|----------|
| result  | bool   | 请求是否成功   |
| code    | int    | 返回的状态码   |
| message | string | 描述信息     |
| data    | dict   | 导出的配置数据 |

#### data字段说明

| 字段           | 类型   | 描述                                      |
|--------------|------|------------------------------------------|
| rule         | dict | 告警策略配置，key为文件路径，value为YAML格式的配置内容    |
| notice       | dict | 告警组配置，key为文件路径，value为YAML格式的配置内容      |
| action       | dict | 处理套餐配置，key为文件路径，value为YAML格式的配置内容     |
| grafana      | dict | Grafana仪表盘配置，key为文件路径，value为JSON格式的配置内容 |
| assign_group | dict | 分派规则组配置，key为文件路径，value为YAML格式的配置内容    |
| recording_rule | dict | 预计算规则配置，key为文件路径，value为YAML格式的配置内容  |

其他响应格式与配置说明与 `as_code_export_config` 保持一致。
