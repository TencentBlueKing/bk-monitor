## Functional Description

Update a collector plugin configuration and return the plugin ID, plugin name and the plugin's current
Data ID. The request method is PUT.

## Request Parameters

### Authentication Headers

| Field          | Type   | Required                     | Description                                    |
| -------------- | ------ | ---------------------------- | ---------------------------------------------- |
| bk_app_code    | string | Yes                          | BlueKing app ID                                |
| bk_app_secret  | string | Yes                          | BlueKing app secret                            |
| bk_username    | string | Yes                          | Username                                       |
| X-Bk-Tenant-Id | string | Required for all-tenant apps  | Tenant ID of the user represented by the credentials |

Authentication information is passed in the `X-Bkapi-Authorization` request header as a JSON string composed
of `bk_app_code`, `bk_app_secret` and `bk_username`.

All-tenant applications must pass `X-Bk-Tenant-Id` explicitly. For single-tenant applications that are already
authenticated by app credentials, the gateway fills it in with the app tenant when omitted, and the filled value
must also match the user tenant.

### Path Parameters

| Field               | Type | Required | Description         |
| ------------------- | ---- | -------- | ------------------- |
| collector_plugin_id | int  | Yes      | Collector plugin ID |

### Request Body Parameters

| Field                      | Type   | Required | Description                                                       |
| -------------------------- | ------ | -------- | ----------------------------------------------------------------- |
| collector_plugin_name      | string | Yes      | Collector plugin name                                             |
| description                | string | No       | Plugin description                                                |
| data_encoding              | string | No       | Log character set                                                 |
| is_display_collector       | bool   | No       | Whether collectors are visible to users                            |
| is_allow_alone_data_id     | bool   | No       | Whether an independent Data ID is allowed                          |
| is_allow_alone_etl_config  | bool   | No       | Whether independent cleaning configuration is allowed              |
| is_allow_alone_storage     | bool   | No       | Whether independent storage is allowed                             |
| etl_config                 | string | No       | Cleaning configuration; checked with `etl_params` and `fields`     |
| etl_params                 | object | No       | Cleaning template parameters                                      |
| fields                     | array  | No       | Cleaning fields                                                   |
| params                     | array  | No       | Collector plugin parameters                                       |
| index_settings             | object | No       | Index settings                                                    |
| storage_cluster_id         | int    | No       | Storage cluster ID; checked when independent storage is disabled    |
| retention                  | int    | No       | Data retention; checked together with other storage parameters      |

## Call Example

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/1/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
data = {
    "collector_plugin_name": "Example Plugin",
    "description": "Example Plugin",
}
response = requests.put(url, headers=headers, json=data)
print(response.json())
```

## Response Example

The `bk_data_id` response has two shapes, determined by the update parameters and the plugin's current state:

| Scenario | Parameter condition | `bk_data_id` |
| -------- | ------------------- | ------------ |
| Refresh triggered | `is_allow_alone_data_id` is false | Number |
| Existing Data ID kept | The condition above does not hold and the plugin already has a Data ID | Number |
| No Data ID | No refresh triggered and the plugin has no Data ID | `null` |

With a Data ID:

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "collector_plugin_name": "Example Plugin",
    "bk_data_id": 1001
  }
}
```

Without a Data ID:

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "collector_plugin_name": "Example Plugin",
    "bk_data_id": null
  }
}
```

## Failure Response Example

```json
{
  "result": false,
  "code": "3600400",
  "message": "参数校验失败（3600400）",
  "data": null,
  "errors": null
}
```

## Response Fields

| Field                 | Type   | Description                                             |
| --------------------- | ------ | ------------------------------------------------------- |
| collector_plugin_id   | int    | Collector plugin ID                                     |
| collector_plugin_name | string | Collector plugin name                                   |
| bk_data_id            | int    | Plugin's Data ID; `null` when the plugin has no Data ID  |

## Notes

- The interface uses PUT and the path contains `collector_plugin_id`.
- The update interface determines whether to refresh the Data ID only by `is_allow_alone_data_id`.
- `is_create_public_data_id` is supported only by the create interface and is not accepted by the update interface.
- The update interface returns the plugin's current `bk_data_id`, not only at creation time.
- `null` is returned when the plugin has no Data ID; callers should not assume it always exists.
- This is a private resource; application authorization is required before calling it.
- The `message` field carries the original error reason text returned by the server.
