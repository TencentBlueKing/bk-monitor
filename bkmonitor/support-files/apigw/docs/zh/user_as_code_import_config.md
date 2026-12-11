### 功能描述

用户态导入 AsCode 配置。接口支持个人 `access_token` 及其他网关用户态认证方式，并在后端按本次导入涉及的配置类型对当前用户执行严格的业务 IAM 权限校验。

`POST /user/as_code/import_config/`

### 认证与权限说明

- 必须通过 API 网关用户认证（支持个人 `access_token`，`oauth2PersonalClientEnabled: true`）。
- 目标业务必须属于当前认证用户的租户；若同时传入 `bk_biz_id` 与 `space_uid`，两者必须指向同一空间。
- 业务级 IAM 权限校验（严格 AND 语义）：
  - 全量导入（`incremental=false`）：由于会清理当前 `app` 下未传入的策略、分派规则、处理套餐与告警组，至少要求具备策略管理（`manage_rule_v2`）与告警组管理（`manage_notify_team_v2`）权限；若包含 `recording_rule/` 需额外具备预计算规则管理（`manage_recording_rule_v2`）权限；若包含 `grafana/` 需额外具备仪表盘管理权限。
  - 增量导入（`incremental=true`）：按 `configs` 中实际包含的目录前缀校验对应写权限：
    - `rule/`、`action/`、`assign_group/`：`manage_rule_v2`
    - `notice/`、`duty/`：`manage_notify_team_v2`
    - `recording_rule/`：`manage_recording_rule_v2`
    - `grafana/`：仪表盘管理权限（`manage_dashboard_v2` / `manage_datasource_v2`，或 `new_dashboard` + 空间全量 `edit_single_dashboard`）
    - 不含上述目录前缀时，至少校验业务访问（`view_business_v2`）权限。

### 请求参数

| 字段      | 类型      | 必选 | 描述                  |
|---------|---------|----|---------------------|
| bk_biz_id | int | 否  | 业务ID，与space_uid至少需要提供一个 |
| space_uid | str | 否  | 空间UID，与bk_biz_id至少需要提供一个 |
| configs | dict    | 是  | 文件内容，key为文件路径，value为文件内容字符串 |
| app     | str  | 否  | 配置分组，默认as_code       |
| overwrite | bool    | 否  | 是否跨分组覆盖同名配置，默认false |
| incremental | bool | 否 | 是否增量导入，默认false |

**参数约束：**
- `bk_biz_id` 和 `space_uid` 至少需要提供一个；同时提供时必须匹配同一空间
- 如果只提供 `space_uid`，系统会自动转换为对应的 `bk_biz_id`

### 请求参数示例

```json
{
    "bk_biz_id": 2,
    "configs": {
      "rule/xxx.yaml": "xxxx",
      "notice/xxx.yaml": "xxxx"
    },
    "app": "as_code",
    "overwrite": false,
    "incremental": true
}
```

### 响应参数

| 字段      | 类型     | 描述       |
|---------|--------|----------|
| result  | bool   | 请求是否成功   |
| code    | int    | 返回的状态码   |
| message | string | 描述信息     |
| data    | dict   | 导入结果数据   |

#### data字段说明

| 字段      | 类型        | 描述                           |
|---------|-----------|------------------------------|
| result  | bool      | 导入是否成功                       |
| message | string    | 导入描述信息，失败时包含错误数量信息           |
| data    | dict/null | 导入返回数据，成功时为空字典，失败时为null     |
| errors  | dict      | 错误信息，key为配置文件路径，value为错误详情 |

### 响应参数示例

**成功响应：**
```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": {
        "result": true,
        "message": "",
        "data": {},
        "errors": {}
    }
}
```

**失败响应：**
```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": {
        "result": false,
        "message": "2 configs import failed",
        "data": null,
        "errors": {
            "rule/xxx.yaml": "配置解析失败: 缺少必填字段",
            "notice/yyy.yaml": "告警组不存在"
        }
    }
}
```

其他各配置类型说明（含 `recording_rule/`）与 `as_code_import_config` 保持一致。
