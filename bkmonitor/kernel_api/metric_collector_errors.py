"""腾讯云 ConfigMap 写入失败时，采集 MCP 可公开的错误详情。"""

from core.errors.collecting import CollectConfigDeployError, CollectConfigParamsError

MAX_REPORTED_FILES = 20


def _validation_errors(rows):
    if not isinstance(rows, list):
        return []
    keys = ("code", "path", "message")
    return [
        {key: row[key] for key in keys}
        for row in rows
        if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in keys)
    ]


class ConfigMapValidationError(CollectConfigParamsError):
    public_error_type = CollectConfigParamsError.__name__

    @classmethod
    def from_error(cls, exc):
        data = exc.data
        if not isinstance(data, dict) or data.get("valid") is not False or not isinstance(data.get("files"), list):
            return None

        # 静态校验只生成固定文案和受控路径。用请求中的下标定位，避免返回原始 UID 或文件名。
        errors = _validation_errors(data.get("errors"))
        files = []
        payload = {"errors": errors, "files": files}
        for index, row in enumerate(data["files"]):
            file_errors = _validation_errors(row.get("errors")) if isinstance(row, dict) else []
            if not file_errors:
                continue
            if len(files) == MAX_REPORTED_FILES:
                payload["files_truncated"] = True
                break
            files.append({"index": index, "errors": file_errors})
        if not errors and not files:
            return None
        first = (errors or files[0]["errors"])[0]
        message = "{code} ({path}): {message}".format(**first)
        return cls(msg=message, data=payload)


class ConfigMapDeploymentError(CollectConfigDeployError):
    public_error_type = CollectConfigDeployError.__name__

    @classmethod
    def from_error(cls, exc):
        data = exc.data
        if not isinstance(data, dict) or data.get("status") != "FAILED":
            return None
        config_id, deployment_id, can_rollback = (data.get(key) for key in ("id", "deployment_id", "can_rollback"))
        if type(config_id) is not int or config_id <= 0 or type(deployment_id) is not int or deployment_id <= 0:
            return None
        if type(can_rollback) is not bool:
            return None
        return cls(
            str(exc),
            data={
                "id": config_id,
                "deployment_id": deployment_id,
                "status": "FAILED",
                "can_rollback": can_rollback,
                "next_actions": [
                    f"配置 {config_id} 已保存，请勿重复创建。使用相同 bk_biz_id 和 id 调用 get_metric_collector_status 查询状态。",
                    "经用户确认后，使用相同 bk_biz_id 和 id 调用 retry_metric_collector（confirm=true）。",
                ],
            },
        )


CONFIGMAP_WRITE_ERRORS = (ConfigMapValidationError, ConfigMapDeploymentError)
