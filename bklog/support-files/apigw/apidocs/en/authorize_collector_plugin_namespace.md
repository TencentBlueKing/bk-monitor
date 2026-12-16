## Functional Description

Deliver the public Data ID of a collector plugin to a specified BKBase project. The interface is idempotent;
success means the request has been accepted downstream, and resource readiness is updated asynchronously downstream.

## Request Parameters

### Authentication Headers

| Field          | Type   | Required                   | Description                                    |
| -------------- | ------ | -------------------------- | ---------------------------------------------- |
| bk_app_code    | string | Yes                        | BlueKing app ID                                |
| bk_app_secret  | string | Yes                        | BlueKing app secret                            |
| bk_username    | string | Yes                        | Username                                       |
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

### Request Body Parameters

| Field     | Type   | Required | Description                                                        |
| --------- | ------ | -------- | ------------------------------------------------------------------ |
| bk_biz_id | int    | Yes      | Business the plugin belongs to; must equal the plugin's business     |
| namespace | string | Yes      | English name of the target project, up to 64 characters              |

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
response = requests.post(url, headers=headers, json={"bk_biz_id": 2, "namespace": "example_project"})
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
    "namespace": "example_project",
    "data_id_name": "bkm_did_1001_abcdefghijkl",
    "is_authorized": true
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

| Field               | Type   | Description                                                  |
| ------------------- | ------ | ------------------------------------------------------------ |
| collector_plugin_id | int    | Collector plugin ID                                          |
| bk_data_id          | int    | Public Data ID of the plugin                                 |
| namespace           | string | English name of the target project                           |
| data_id_name        | string | Name of the DataId resource in the target project            |
| is_authorized       | bool   | Whether the delivery was accepted downstream                 |

## Notes

- Call timing: after the plugin creation interface returns with `bk_data_id`; existing plugins can be called
  at any time.
- A missing, cross-tenant or public plugin returns `3633003` for whitelisted applications and superusers.
- A business mismatch or a POST call by a regular user returns `3600403`; a plugin without a Data ID returns
  `3633121`.
- Missing parameters or a `namespace` longer than 64 characters returns `3600400`; see the failure response
  example for the response shape.
- POST is available only to whitelisted applications and superusers; it does not check whether the target
  project is visible to the current user. Existence, owning business and managed-project checks are
  performed downstream.
- If the downstream reports that the DataId is not registered in bkmonitor or bklog, registration of the
  public Data ID is incomplete or failed; retry with backoff.
- Errors such as a missing project, a project without a business, a managed project, an unregistered
  Data ID, or a delivery failure are passed through with the downstream reason. The `message` field carries
  the error reason text.
