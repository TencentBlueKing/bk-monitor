## Functional Description

Create a collector plugin and return the plugin ID, plugin name and the plugin's Data ID.
Plugin creation and Data ID allocation are completed in the same transaction.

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

### Request Body Parameters

| Field                      | Type   | Required | Description                                                        |
| -------------------------- | ------ | -------- | ------------------------------------------------------------------ |
| collector_plugin_name      | string | Yes      | Collector plugin name                                              |
| collector_plugin_name_en   | string | Yes      | English name of the plugin, 5 to 50 characters                      |
| collector_scenario_id      | string | Yes      | Collection scenario ID                                             |
| category_id                | string | Yes      | Data category                                                      |
| etl_processor              | string | Yes      | Data processor                                                     |
| bk_biz_id                  | int    | No       | Business the plugin belongs to; defaults to 0 when omitted          |
| is_create_public_data_id   | bool   | No       | Whether to create a public Data ID; defaults to false              |
| is_display_collector       | bool   | No       | Whether collectors are visible to users                             |
| is_allow_alone_data_id     | bool   | No       | Whether an independent Data ID is allowed                           |
| is_allow_alone_etl_config  | bool   | No       | Whether independent cleaning configuration is allowed               |
| is_allow_alone_storage     | bool   | No       | Whether independent storage is allowed                              |
| is_create_storage          | bool   | No       | Whether to create storage                                          |
| description                | string | No       | Plugin description                                                 |
| data_encoding              | string | No       | Log character set                                                  |
| storage_cluster_id         | int    | No       | Storage cluster ID; checked when independent storage is off         |
| etl_config                 | string | No       | Cleaning configuration; checked with `etl_params` and `fields`      |
| etl_params                 | object | No       | Cleaning template parameters                                       |
| fields                     | array  | No       | Cleaning fields                                                    |
| retention                  | int    | No       | Data retention; checked with other storage parameters               |

## Call Example

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
data = {
    "bk_biz_id": 2,
    "collector_plugin_name": "Example Plugin",
    "collector_plugin_name_en": "example_plugin",
    "collector_scenario_id": "row",
    "category_id": "application",
    "etl_processor": "bkbase",
    "is_create_public_data_id": True,
}
response = requests.post(url, headers=headers, json=data)
print(response.json())
```

## Response Example

The `bk_data_id` response has two shapes, determined by the creation parameters:

| Scenario | Parameter condition | `bk_data_id` |
| -------- | ------------------- | ------------ |
| Public Data ID created | `is_create_public_data_id` is true | Number |
| Independent config disabled | Any of the three `is_allow_alone_*` flags is false | Number |
| No Data ID | `is_create_public_data_id` is false and all three `is_allow_alone_*` flags are true | `null` |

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

- Plugin creation and Data ID allocation happen in the same transaction; the returned value is the plugin's
  own Data ID.
- Creating a public Data ID is the main scenario; the three independent-configuration flags can also make
  the plugin hold a Data ID.
- `bk_data_id` may be `null`; callers should not assume it always exists.
- This is a private resource; application authorization is required before calling it.
- The `message` field carries the original error reason text returned by the server.
