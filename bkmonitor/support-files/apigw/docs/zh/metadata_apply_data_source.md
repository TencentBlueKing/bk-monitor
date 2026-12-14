### 功能描述

将当前租户在 `bkmonitor` 或 `bklog` 已登记的 DataId 以原名下发到目标项目。目标配置的 `metadata.namespace` 为目标项目，`spec.bizId` 为该项目所属业务。副本复用原 Data ID、Kafka channel 和 topic。仅供内部应用调用，需要应用认证和资源权限。

BKBase 接受下发后，metadata 更新目标项目的本地 DataIdConfig 登记。重复调用更新同名资源。对旧接口已共享的项目，再次调用会替换本地的 `bkm_datasource_{bk_data_id}` 登记。

### 请求方法与路径

`POST /app/metadata/apply_data_source/`

### 请求参数

| 字段 | 类型 | 必选 | 描述 |
| --- | --- | --- | --- |
| bk_tenant_id | string | 否 | 沿用请求租户上下文；有请求租户时优先使用请求租户 |
| bk_data_id | int | 是 | 当前租户已有的数据源 ID |
| target_namespace | string | 是 | DataId 的目标 namespace，最长 64 字符，受管命名空间 bkmonitor、bklog 除外 |
| bk_biz_id | int | 否 | 目标项目所属业务 ID。省略时查询 BKBase 项目的业务归属 |
| alias | string | 否 | 目标数据源别名，2 至 100 个字符。默认使用监控数据源名称 data_name 的前 100 个字符，名称不足 2 个字符时使用资源名 |
| description | string | 否 | 目标数据源描述，0 至 256 个字符。传空字符串时 BKBase 创建 DataSource 会使用资源名作为描述。省略时默认为 `来源于监控平台的 DataID {bk_data_id}` |

两个字段可分别指定。重复调用时，省略的字段使用上述默认值。BKBase 仅在首次创建同名 DataSource 时使用 DataId 的别名和描述，重新下发 DataId 不会覆盖已有 DataSource 的展示信息。

### 请求示例

```json
{
  "bk_data_id": 1605502,
  "target_namespace": "shared",
  "bk_biz_id": 591
}
```

### 响应示例

```json
{
  "result": true,
  "code": 0,
  "message": "OK",
  "data": {
    "bk_data_id": 1605502,
    "name": "bkm_did_1605502_example",
    "target_namespace": "shared"
  }
}
```

`name` 为源 DataId 在目标项目中沿用的资源名称。成功表示 BKBase 已接受下发请求，资源就绪状态由 BKBase 异步更新。
