"""Offline contract, determinism, and security-hygiene tests for Monitor Whale agent plugins."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_BUILDER_PATH = _PLUGIN_ROOT / "scripts" / "build_plugins.py"
_SPEC = importlib.util.spec_from_file_location("monitor_whale_build_plugins", _BUILDER_PATH)
builder = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(builder)


def test_canonical_source_passes_open_source_hygiene():
    errors = builder.check_source_tree(_PLUGIN_ROOT)
    assert errors == []


def test_build_all_five_targets_and_verify_contracts(tmp_path):
    out_a = tmp_path / "build-a"
    out_b = tmp_path / "build-b"
    manifest_a = builder.build_all(out_a, environment="stage")
    manifest_b = builder.build_all(out_b, environment="stage")

    assert set(manifest_a.keys()) == set(builder.ALL_TARGETS)
    # Deterministic ZIP archives must produce identical SHA-256 digests across builds.
    assert manifest_a == manifest_b
    assert (out_a / "checksums.json").is_file()

    # 1. WorkBuddy Expert contract
    wb_zip = out_a / manifest_a["workbuddy-expert"]["file"]
    with ZipFile(wb_zip) as zf:
        wb_plugin = json.loads(zf.read("bk-monitor-whale/.codebuddy-plugin/plugin.json").decode("utf-8"))
        wb_mcp = json.loads(zf.read("bk-monitor-whale/.mcp.json").decode("utf-8"))
        wb_schema = json.loads(zf.read("bk-monitor-whale/token-schema.json").decode("utf-8"))
        wb_agent = zf.read("bk-monitor-whale/agents/bk-monitor-whale.md").decode("utf-8")

    assert wb_plugin["expertType"] == "agent"
    assert wb_plugin["agentName"] == "bk-monitor-whale"
    assert len(wb_plugin["quickPrompts"]) == 3
    assert wb_plugin["quickPrompts"][0] == wb_plugin["defaultInitPrompt"]
    assert wb_plugin["mcpServers"] == "./.mcp.json"
    server = wb_mcp["mcpServers"]["bk-monitor-whale"]
    assert server["type"] == "http"
    assert server["headers"]["Authorization"] == "Bearer ${BK_MONITOR_TOKEN}"
    assert server["x-workbuddy"]["auth"]["tokenSchema"]["fields"][0]["key"] == "BK_MONITOR_TOKEN"
    assert wb_schema["fields"][0]["type"] == "password"
    assert "show_widget" in wb_agent
    assert "whale_get_alert_evidence" in wb_agent

    # 2. WorkBuddy Enterprise Connector contract
    conn_zip = out_a / manifest_a["workbuddy-connector"]["file"]
    with ZipFile(conn_zip) as zf:
        conn_mcp = json.loads(zf.read("bk-monitor-whale/mcp.json").decode("utf-8"))
        assert conn_mcp["mcpServers"]["bk-monitor-whale"]["type"] == "streamableHttp"
        assert "bk-monitor-whale/skills/SKILL.md" in zf.namelist()
        assert "bk-monitor-whale/token-schema.json" in zf.namelist()
        assert "bk-monitor-whale/icon.svg" in zf.namelist()

    # 3. Cursor contract
    cursor_zip = out_a / manifest_a["cursor"]["file"]
    with ZipFile(cursor_zip) as zf:
        cur_plugin = json.loads(zf.read("bk-monitor-whale/.cursor-plugin/plugin.json").decode("utf-8"))
        cur_mcp = json.loads(zf.read("bk-monitor-whale/.mcp.json").decode("utf-8"))
        names = set(zf.namelist())
    assert cur_plugin["minClientVersions"]["cursor"] == "2.6.0"
    assert cur_mcp["mcpServers"]["bk-monitor-whale"]["headers"]["Authorization"] == "Bearer ${env:BK_MONITOR_TOKEN}"
    for skill in ("bk-monitor-whale", "whale-setup", "whale-status", "whale-switch"):
        assert f"bk-monitor-whale/skills/{skill}/SKILL.md" in names

    # 4. Codex contract
    codex_zip = out_a / manifest_a["codex"]["file"]
    with ZipFile(codex_zip) as zf:
        marketplace = json.loads(zf.read(".agents/plugins/marketplace.json").decode("utf-8"))
        codex_mcp = json.loads(zf.read("plugins/bk-monitor-whale/.mcp.json").decode("utf-8"))
        codex_plugin = json.loads(zf.read("plugins/bk-monitor-whale/.codex-plugin/plugin.json").decode("utf-8"))
    assert marketplace["plugins"][0]["name"] == "bk-monitor-whale"
    assert codex_mcp["mcpServers"]["bk-monitor-whale"]["bearer_token_env_var"] == "BK_MONITOR_TOKEN"
    assert len(codex_plugin["interface"]["defaultPrompt"]) == 3

    # 5. Claude Code contract
    claude_zip = out_a / manifest_a["claude"]["file"]
    with ZipFile(claude_zip) as zf:
        cl_plugin = json.loads(zf.read("bk-monitor-whale/.claude-plugin/plugin.json").decode("utf-8"))
        cl_mcp = json.loads(zf.read("bk-monitor-whale/.mcp.json").decode("utf-8"))
    assert cl_plugin["userConfig"]["BK_MONITOR_TOKEN"]["sensitive"] is True
    assert cl_mcp["mcpServers"]["bk-monitor-whale"]["headers"]["Authorization"] == (
        "Bearer ${user_config.BK_MONITOR_TOKEN}"
    )


def test_builder_rejects_in_repo_output_and_unsafe_urls(tmp_path):
    with pytest.raises(ValueError, match="external --out-dir"):
        builder.build_all(_PLUGIN_ROOT / "dist")

    repo_root = builder.find_repo_root(_PLUGIN_ROOT)
    assert repo_root is not None
    with pytest.raises(ValueError, match="Git repository or worktree"):
        builder.build_all(repo_root / "tmp-plugin-out")

    with pytest.raises(ValueError, match="https://"):
        builder.validate_https_url("http://apigw.example.com/mcp/", field_name="mcp_url")

    with pytest.raises(ValueError, match="embedded credentials"):
        builder.validate_https_url("https://" + "user:pass" + "@" + "apigw.example.com/mcp/", field_name="mcp_url")

    with pytest.raises(ValueError, match="credentials"):
        builder.validate_https_url("https://apigw.example.com/mcp/?token=abc", field_name="mcp_url")


def test_hygiene_scanner_flags_private_domains_ips_and_secrets():
    synthetic_domain = ".".join(("secret", "corp", "internal"))
    synthetic_ip = ".".join(("10", "20", "30", "40"))
    synthetic_access = "ACCESS_" + "TOKEN=synthetic_secret_value_12345"
    synthetic_monitor_tok = "BK_MONITOR_" + "TOKEN=synthetic_personal_tok_98765"
    synthetic_bearer = "Bearer " + "syntheticTokenValue12345"
    sample = f"Visit https://{synthetic_domain} and {synthetic_ip} with {synthetic_access} {synthetic_monitor_tok} {synthetic_bearer}"
    errors = builder.scan_text_hygiene("sample.md", sample)
    assert any("unapproved domain" in err for err in errors)
    assert any("literal IP address" in err for err in errors)
    assert sum("nonempty credential assignment" in err for err in errors) >= 1


def test_build_all_writes_nothing_to_disk_when_archive_verification_fails(tmp_path, monkeypatch):
    out_dir = tmp_path / "atomic-out"
    monkeypatch.setattr(builder, "verify_archive_bytes", lambda *_a, **_kw: ["simulated failure"])
    with pytest.raises(ValueError, match="failed hygiene scan"):
        builder.build_all(out_dir, targets=("cursor",))
    assert not out_dir.exists()
