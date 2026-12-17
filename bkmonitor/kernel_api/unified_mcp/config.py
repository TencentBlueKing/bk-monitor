"""Explicitly authorized user configuration operations, independent of MCP Server grants."""

import json
import posixpath
from dataclasses import replace

from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from kernel_api.unified_mcp.registry import (
    NATIVE_PERMISSIONS,
    TOOL_ACTIONS,
    ToolDefinition,
    _native_permission,
    get_route_tool,
)


def resolve_config_tool(path: str) -> ToolDefinition | None:
    """Recognize the existing POST resource even on requests with an incorrect method."""
    if not path.startswith("/api/v4/"):
        return None
    tool = get_route_tool("POST", path)
    return config_tool(tool) if tool else None


def config_tool(tool: ToolDefinition) -> ToolDefinition | None:
    """Only reviewed mutations with personal-token access may use the direct write path."""
    if not tool.personal_enabled or tool.risk != "mutation":
        return None
    name = tool.name
    # Keep the ownership checks. Profiling plan changes need the collection action even
    # when the SaaS page permits business viewers to inspect the target.
    spec = NATIVE_PERMISSIONS.get(name) or _native_permission(TOOL_ACTIONS.get(name, ""))
    action = spec["action_id"]
    if TOOL_ACTIONS.get(name) == "using_profiling_collect_mcp":
        action = TOOL_ACTIONS[name]
    if (
        tool.backend_method != "POST"
        or not tool.requires_confirmation
        or tool.permission_exempt
        or spec["system_id"] != "bk_monitorv3"
        or spec["resource_type"] != "space"
        or spec.get("conditional")
        or (not action.startswith("manage_") and action != "using_profiling_collect_mcp")
        or set(tool.additional_iam_actions) - {action}
    ):
        raise ImproperlyConfigured(f"Inconsistent user configuration policy for {name}")
    return replace(
        tool,
        description=tool.source_description,
        iam_action=action,
        native_permission={**spec, "action_id": action},
        config_only=True,
    )


def validate_config_payload(tool, args):
    """Reject mixed imports before dispatch. The legacy importer silently drops non-dashboard paths."""
    if tool.name not in {"create_dashboard", "update_dashboard"}:
        return
    for path, content in args["configs"].items():
        if (
            not path.startswith("grafana/")
            or not path.endswith(".json")
            or posixpath.normpath(path) != path
            or "\\" in path
        ):
            raise ValidationError({"configs": "Expected dashboard JSON paths under grafana/."})
        try:
            dashboard = json.loads(content)
        except (ValueError, RecursionError) as exc:
            raise ValidationError({"configs": "Invalid dashboard JSON content."}) from exc
        if not isinstance(dashboard, dict):
            raise ValidationError({"configs": "Each dashboard must contain a JSON object."})
