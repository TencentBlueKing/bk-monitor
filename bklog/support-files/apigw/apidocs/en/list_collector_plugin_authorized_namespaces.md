## Functional Description

Query the BKBase projects in which the public Data ID of a collector plugin has been registered.
An empty array is returned when there is no registration.

## Request Parameters

### Authentication Headers

| Field          | Type   | Required                    | Description                                    |
| -------------- | ------ | --------------------------- | ---------------------------------------------- |
| bk_app_code    | string | Yes                         | BlueKing app ID                                |
| bk_app_secret  | string | Yes                         | BlueKing app secret                            |
| bk_username    | string | Yes                         | Username                                       |
| X-Bk-Tenant-Id | string | Required for all-tenant apps | Tenant ID of the user represented by the credentials |

Authentication information is passed in the `X-Bkapi-Authorization` request header as a JSON string composed
of `bk_app_code`, `bk_app_secret` and `bk_username`.

All-tenant applications must pass `X-Bk-Tenant-Id` explicitly. For single-tenant applications that are already
authenticated by app credentials, the gateway fills it in with the app tenant when omitted, and the filled value
must also match the user tenant.

### Path Parameters

| Field               | Type | Required | Description         |
| ------------------- | ---- | -------- | ------------------- |
| collector_plugin_id | int  | Yes      | Collector plugin ID |

### Query Parameters

| Field     | Type | Required | Description                                                    |
| --------- | ---- | -------- | -------------------------------------------------------------- |
| bk_biz_id | int  | Yes      | Business the plugin belongs to; must equal the plugin's business |

## Call Example

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/1/authorized_namespaces/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
response = requests.get(url, headers=headers, params={"bk_biz_id": 2})
print(response.json())
```

## Response Example

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "bk_data_id": 1001,
    "namespaces": [
      {
        "namespace": "example_project",
        "data_id_name": "bkm_did_1001_abcdefghijkl",
        "status": "ok"
      }
    ]
  }
}
```

## Failure Response Example

```json
{
  "result": false,
  "code": "3633121",
  "message": "采集插件没有 Data ID（3633121）",
  "data": null,
  "errors": null
}
```

## Response Fields

| Field                   | Type   | Description                                     |
| ----------------------- | ------ | ----------------------------------------------- |
| collector_plugin_id     | int    | Collector plugin ID                             |
| bk_data_id              | int    | Public Data ID of the plugin                    |
| namespaces              | array  | Registered projects, empty when none registered |
| namespaces.namespace    | string | English name of the project                     |
| namespaces.data_id_name | string | Name of the DataId resource in that project     |
| namespaces.status       | string | Downstream registration status, returned as is  |

## Notes

- Non-whitelisted callers are checked against the business, and the requested business must match the
  plugin's business.
- For whitelisted applications and superusers, public plugins and plugins from another tenant are treated as
  missing (`3633003`); a GET on a public plugin by a regular user returns `3600403`.
- A business mismatch returns `3600403`; a plugin without a Data ID returns `3633121`; missing parameters
  return `3600400`. See the failure response example for the response shape.
- Query failures are passed through with the downstream reason. The `message` field carries the error
  reason text.
