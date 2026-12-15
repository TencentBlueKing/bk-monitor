#!/usr/bin/env python3
"""Deterministic multi-host plugin builder & hygiene validator for BlueKing Monitor Whale.

Builds distributable plugin archives from the single canonical source (`canonical/spec.json` and
`canonical/skills/*/SKILL.md`) for five host targets:
  1. workbuddy-expert    (.codebuddy-plugin/plugin.json + .mcp.json + token-schema + agent)
  2. workbuddy-connector (enterprise connector mcp.json + token-schema + skills/SKILL.md)
  3. cursor              (.cursor-plugin/plugin.json + .mcp.json + rules + 4 skills)
  4. codex               (.agents/plugins/marketplace.json + plugins/bk-monitor-whale/.codex-plugin)
  5. claude              (.claude-plugin/plugin.json + .mcp.json + 4 skills)

No deployment-specific URLs or credentials are stored in git; pass `--mcp-url` and
`--token-doc-url` at build time and write outputs outside the repository (`--out-dir`).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import ipaddress
import json
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_DIR = PLUGIN_ROOT / "canonical"
ASSETS_DIR = PLUGIN_ROOT / "assets"

ALL_TARGETS = (
    "workbuddy-expert",
    "workbuddy-connector",
    "cursor",
    "codex",
    "claude",
)

DETERMINISTIC_ZIP_TIME = (2025, 1, 1, 0, 0, 0)

PUBLIC_ALLOWED_DOMAINS = frozenset({"example.com", "github.com", "opensource.org", "bkai.tencent.com", "www.w3.org"})
_DOMAIN_RE = re.compile(r"(?i)\b(?:[a-z0-9-]+\.)+(?:com|net|org|cn|io|dev|cloud|internal|local)\b")
_IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6_RE = re.compile(r"(?i)(?<![\w:])(?:[a-f0-9]{0,4}:){2,}[a-f0-9:.]*(?![\w:])")
_EMAIL_OR_LOCAL_PATH_RE = re.compile(
    "/" + r"Users/[^\s`]+|" + "/" + r"home/[^\s`]+|[\w.+-]+@[\w.-]+\.[a-z]{2,}",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RE = re.compile(
    r"""(?i)(?:\b[A-Z_]*(?:APP_SECRET|ACCESS_TOKEN|API_KEY|PASSWORD|SECRET_KEY|BK_MONITOR_TOKEN)['"]?\s*[:=]\s*['"]?(?!<|\$\{)[^\s'"#},]{6,}|\bBearer\s+(?!<|\$\{|prefix\b)[A-Za-z0-9._~+/=-]{8,})"""
)
_FORBIDDEN_ARCHIVE_PARTS = frozenset({".git", ".env", ".DS_Store", "__pycache__", ".venv", "node_modules"})


def load_spec(canonical_dir: Path = CANONICAL_DIR) -> dict:
    spec_path = canonical_dir / "spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError("canonical/spec.json must be a JSON object")
    required = {
        "plugin_name",
        "version",
        "license",
        "author",
        "mcp_server_name",
        "token_env_var",
        "default_mcp_url",
        "default_token_doc_url",
        "display_name",
        "profession",
        "display_description",
        "default_init_prompt",
        "quick_prompts",
        "tools",
        "scenarios",
        "skills",
    }
    missing = sorted(required - set(spec.keys()))
    if missing:
        raise ValueError(f"canonical/spec.json missing required fields: {missing}")
    if len(spec["quick_prompts"]) != 3:
        raise ValueError("canonical/spec.json must define exactly 3 quick_prompts")
    if spec["quick_prompts"][0] != spec["default_init_prompt"]:
        raise ValueError("quick_prompts[0] must match default_init_prompt")
    if len(spec["tools"]) != 7:
        raise ValueError("canonical/spec.json must declare all 7 Monitor Whale MCP tools")
    if len(spec["scenarios"]) != 10:
        raise ValueError("canonical/spec.json must cover all 10 Monitor Whale observability scenarios")
    return spec


def validate_https_url(url: str, *, field_name: str, require_public_placeholder: bool = False) -> str:
    clean = str(url or "").strip()
    parts = urlsplit(clean)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"{field_name} must be a valid https:// URL")
    if parts.username or parts.password:
        raise ValueError(f"{field_name} must not contain embedded credentials")
    if any(token_word in parts.query.lower() for token_word in ("token=", "secret=", "password=", "key=")):
        raise ValueError(f"{field_name} query string must not contain credentials")
    host = (parts.hostname or "").lower()
    if require_public_placeholder and host != "example.com" and not host.endswith(".example.com"):
        raise ValueError(f"{field_name} in repository source must use an example.com placeholder host")
    return clean


def scan_text_hygiene(
    name: str,
    content: str,
    *,
    allow_domains: set[str] | None = None,
) -> list[str]:
    """Scan text for forbidden domains, IPs, local paths, personal emails, or secret material."""
    errors: list[str] = []
    allowed = {d.lower() for d in (allow_domains or set())} | set(PUBLIC_ALLOWED_DOMAINS)
    for line_no, line in enumerate(content.splitlines(), 1):
        for domain in _DOMAIN_RE.findall(line):
            lowered = domain.lower()
            if lowered in allowed or lowered.endswith(".example.com"):
                continue
            errors.append(f"{name}:{line_no}: unapproved domain '{domain}'")
        for candidate in _IPV4_RE.findall(line) + _IPV6_RE.findall(line):
            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                continue
            errors.append(f"{name}:{line_no}: literal IP address '{candidate}' is not allowed")
        if _EMAIL_OR_LOCAL_PATH_RE.search(line):
            errors.append(f"{name}:{line_no}: personal email or local home path is not allowed")
        if _SECRET_ASSIGN_RE.search(line):
            errors.append(f"{name}:{line_no}: nonempty credential assignment detected")
    if ("-----" + "BEGIN ") in content and ("PRIVATE " + "KEY-----") in content:
        errors.append(f"{name}: private key material detected")
    return errors


def check_source_tree(plugin_root: Path = PLUGIN_ROOT) -> list[str]:
    """Validate all canonical source files, scripts, docs, and assets stored in git."""
    errors: list[str] = []
    if plugin_root.is_symlink():
        return ["plugin root must not be a symlink"]
    for path in sorted(plugin_root.rglob("*")):
        if path.is_symlink():
            errors.append(f"{path.relative_to(plugin_root)}: symlinks are forbidden")
            continue
        rel = path.relative_to(plugin_root)
        if _FORBIDDEN_ARCHIVE_PARTS.intersection(rel.parts):
            continue
        if path.is_dir():
            continue
        if path.suffix in {".zip", ".pem", ".key", ".pyc", ".pyo"}:
            errors.append(f"{rel.as_posix()}: forbidden artifact or credential file in source tree")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel.as_posix()}: binary files are not allowed in open-source plugin tree")
            continue
        errors.extend(scan_text_hygiene(rel.as_posix(), text))

    spec = load_spec(plugin_root / "canonical")
    validate_https_url(spec["default_mcp_url"], field_name="default_mcp_url", require_public_placeholder=True)
    validate_https_url(
        spec["default_token_doc_url"], field_name="default_token_doc_url", require_public_placeholder=True
    )

    skills_dir = plugin_root / "canonical" / "skills"
    for skill_name in spec["skills"]:
        skill_md = skills_dir / skill_name / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"canonical/skills/{skill_name}/SKILL.md is missing")
            continue
        body = skill_md.read_text(encoding="utf-8")
        if not body.startswith("---\n"):
            errors.append(f"canonical/skills/{skill_name}/SKILL.md missing YAML frontmatter")
    main_skill = (skills_dir / "bk-monitor-whale" / "SKILL.md").read_text(encoding="utf-8")
    for tool in spec["tools"]:
        if tool not in main_skill:
            errors.append(f"canonical main SKILL.md missing tool reference '{tool}'")
    for scenario in spec["scenarios"]:
        if scenario not in main_skill:
            errors.append(f"canonical main SKILL.md missing scenario '{scenario}'")
    if "show_widget" not in main_skill:
        errors.append("canonical main SKILL.md must document WorkBuddy show_widget + Markdown fallback")
    return errors


def _canonical_skills(canonical_dir: Path, spec: dict, token_doc_url: str) -> dict[str, str]:
    skills: dict[str, str] = {}
    default_doc = spec["default_token_doc_url"]
    for skill_name in spec["skills"]:
        text = (canonical_dir / "skills" / skill_name / "SKILL.md").read_text(encoding="utf-8")
        if token_doc_url != default_doc:
            text = text.replace(default_doc, token_doc_url)
        skills[skill_name] = text
    return skills


def _json_bytes(obj: object) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _token_schema_flat(spec: dict, token_doc_url: str, environment: str) -> dict:
    env_label = f"（{environment}）" if environment else ""
    env_en = f" ({environment})" if environment else ""
    token_var = spec["token_env_var"]
    return {
        "title": f"连接蓝鲸监控小鲸{env_label}（个人令牌）",
        "title_en": f"Connect BlueKing Monitor Whale{env_en} (Personal Token)",
        "description": (
            "请填写您的蓝鲸认证中心（BKAUTH）个人访问令牌（API 用途）。"
            "凭证保存在本机宿主客户端（存储方式由宿主客户端管理），不写入仓库；监控小鲸全程在后端进程内执行，无需浏览器登录预热。"
        ),
        "description_en": (
            "Enter your BlueKing BKAUTH personal access token (API scope). Managed locally by your host client; "
            "all Monitor Whale tools run in-process on the backend with no browser cookie warmup."
        ),
        "docUrl": token_doc_url,
        "docLabel": "前往蓝鲸认证中心获取个人令牌（API 用途）",
        "docLabel_en": "Get Personal Access Token from BlueKing Auth",
        "fields": [
            {
                "key": token_var,
                "label": "蓝鲸个人令牌（BKAUTH One Token）",
                "label_en": "BlueKing Personal Token (One Token)",
                "type": "password",
                "required": True,
                "placeholder": "粘贴您的个人 Token（不要带 Bearer 前缀）",
                "placeholder_en": "Paste your personal token (without Bearer prefix)",
                "description": "绑定本人蓝鲸账号，自动以 Authorization: Bearer 注入请求头，继承您的监控业务与可观测只读权限。",
                "description_en": "Bound to your BlueKing account and injected as Authorization: Bearer with your read-only IAM scope.",
            }
        ],
    }


def _workbuddy_agent_markdown(spec: dict, skills: dict[str, str]) -> str:
    main_body = skills["bk-monitor-whale"].split("---\n", 2)[-1].strip()
    setup_body = skills["whale-setup"].split("---\n", 2)[-1].strip()
    return (
        "---\n"
        f"name: {spec['plugin_name']}\n"
        f"description: {spec['display_description']['zh']}\n"
        "---\n\n"
        f"{main_body}\n\n"
        "---\n\n"
        f"{setup_body}\n"
    )


def _cursor_rule_markdown(spec: dict) -> str:
    tools_csv = "、".join(f"`{t}`" for t in spec["tools"])
    return (
        "---\n"
        "description: 蓝鲸监控小鲸 MCP Anywhere 排查路由、快慢路径分流与结构化结果规范\n"
        "alwaysApply: false\n"
        "---\n\n"
        "# 蓝鲸监控小鲸（Monitor Whale）Cursor 排查规则\n\n"
        f"- 可用工具：{tools_csv}。\n"
        "- 不确定业务 ID 时先调 `whale_list_spaces`，禁止猜测正数业务 ID 或负数空间 ID。\n"
        "- 值班告警巡检先调 `whale_get_duty_brief`，单告警排查先调 `whale_get_alert_evidence`，"
        "跨信号深度分析与全 10 类观测下钻再调 `whale_ask`。\n"
        "- 每次调用 `whale_ask` 必须提供唯一 `idempotency_key`，超时重试复用同一个键；"
        "返回 `queued`/`running` 时按 `poll_after_seconds` 调 `whale_get_session` 轮询。\n"
        "- `artifacts[]` 在 Cursor 中降级为清晰的 Markdown 表格与结论要点；严禁打印 `BK_MONITOR_TOKEN`。\n"
    )


def _host_readme(host_label: str, spec: dict, mcp_url: str, token_doc_url: str) -> str:
    token_var = spec["token_env_var"]
    tools_lines = "\n".join(f"- `{tool}`" for tool in spec["tools"])
    scenarios_csv = "、".join(spec["scenarios"])
    return (
        f"# {spec['display_name']['zh']}（{host_label}）\n\n"
        f"{spec['display_description']['zh']}\n\n"
        "## 覆盖能力\n\n"
        f"- **全 10 类只读观测场景**：{scenarios_csv}\n"
        "- **零浏览器预热**：后端进程内按个人令牌执行 IAM 鉴权与观测查询\n"
        "- **个人会话互通**：支持与监控平台网页端共享个人小鲸会话历史（注意：网页端不自动按 URL 选中会话，可在历史列表中打开）\n\n"
        "## 工具清单（7 个）\n\n"
        f"{tools_lines}\n\n"
        "## 配置要点\n\n"
        f"- MCP Endpoint：`{mcp_url}`\n"
        f"- 个人令牌变量：`{token_var}`（获取地址：{token_doc_url}）\n"
        "- 请勿在仓库或对话中粘贴明文令牌。\n"
    )


def build_target_files(
    target: str,
    *,
    spec: dict,
    skills: dict[str, str],
    svg_bytes: bytes,
    mcp_url: str,
    token_doc_url: str,
    environment: str = "",
) -> dict[str, bytes]:
    plugin_name = spec["plugin_name"]
    server_name = spec["mcp_server_name"]
    token_var = spec["token_env_var"]

    if target == "workbuddy-expert":
        plugin_json = {
            "name": plugin_name,
            "version": spec["version"],
            "description": spec["display_description"]["en"],
            "author": spec["author"],
            "agents": [f"./agents/{plugin_name}.md"],
            "expertType": "agent",
            "agentName": plugin_name,
            "displayName": spec["display_name"],
            "profession": spec["profession"],
            "displayDescription": spec["display_description"],
            "avatar": "avatars/whale.svg",
            "categoryId": spec["category_id"],
            "defaultInitPrompt": spec["default_init_prompt"],
            "plugin": plugin_name,
            "tags": spec["tags"],
            "quickPrompts": spec["quick_prompts"],
            "mcpServers": "./.mcp.json",
        }
        mcp_json = {
            "mcpServers": {
                server_name: {
                    "type": "http",
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer ${{{token_var}}}"},
                    "x-workbuddy": {
                        "displayName": spec["display_name"],
                        "description": spec["display_description"],
                        "icon": "./avatars/whale.svg",
                        "auth": {
                            "type": "token",
                            "tokenSchema": {
                                "title": {
                                    "zh": "配置蓝鲸监控小鲸（个人令牌）",
                                    "en": "Configure BlueKing Monitor Whale (Personal Token)",
                                },
                                "description": {
                                    "zh": "请填写您的蓝鲸 BKAUTH 个人访问令牌（API 用途）。凭据由本机宿主客户端保存，不写入代码仓库，无需浏览器登录预热。",
                                    "en": "Enter your BlueKing BKAUTH personal access token (API scope). Managed locally by your host client; no browser warmup required.",
                                },
                                "docUrl": token_doc_url,
                                "docLabel": {
                                    "zh": "前往蓝鲸认证中心获取个人令牌（API 用途）",
                                    "en": "Get Personal Token from BlueKing Auth",
                                },
                                "fields": [
                                    {
                                        "key": token_var,
                                        "label": {
                                            "zh": "蓝鲸个人令牌（One Token）",
                                            "en": "BlueKing Personal Token (One Token)",
                                        },
                                        "type": "password",
                                        "required": True,
                                        "placeholder": {
                                            "zh": "粘贴您的个人 Token（不要带 Bearer 前缀）",
                                            "en": "Paste your personal token (without Bearer prefix)",
                                        },
                                        "description": {
                                            "zh": "绑定本人蓝鲸账号，自动以 Authorization: Bearer 注入请求头，继承您的监控只读权限。",
                                            "en": "Bound to your BlueKing account and injected as Authorization: Bearer.",
                                        },
                                    }
                                ],
                            },
                        },
                    },
                }
            }
        }
        files = {
            f"{plugin_name}/.codebuddy-plugin/plugin.json": _json_bytes(plugin_json),
            f"{plugin_name}/.mcp.json": _json_bytes(mcp_json),
            f"{plugin_name}/token-schema.json": _json_bytes(_token_schema_flat(spec, token_doc_url, environment)),
            f"{plugin_name}/agents/{plugin_name}.md": _workbuddy_agent_markdown(spec, skills).encode("utf-8"),
            f"{plugin_name}/avatars/whale.svg": svg_bytes,
            f"{plugin_name}/README.md": _host_readme("WorkBuddy 专家", spec, mcp_url, token_doc_url).encode("utf-8"),
        }
        return files

    if target == "workbuddy-connector":
        connector_mcp = {
            "mcpServers": {
                server_name: {
                    "type": "streamableHttp",
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer ${{{token_var}}}"},
                    "timeout": 60000,
                }
            }
        }
        return {
            f"{plugin_name}/mcp.json": _json_bytes(connector_mcp),
            f"{plugin_name}/token-schema.json": _json_bytes(_token_schema_flat(spec, token_doc_url, environment)),
            f"{plugin_name}/skills/SKILL.md": skills["bk-monitor-whale"].encode("utf-8"),
            f"{plugin_name}/icon.svg": svg_bytes,
            f"{plugin_name}/ENTERPRISE_CONNECTOR.md": _host_readme(
                "WorkBuddy 企业连接器", spec, mcp_url, token_doc_url
            ).encode("utf-8"),
        }

    if target == "cursor":
        cursor_plugin = {
            "name": plugin_name,
            "displayName": spec["display_name"]["zh"],
            "version": spec["version"],
            "minClientVersions": {"cursor": spec["cursor_min_version"]},
            "description": spec["display_description"]["zh"],
            "author": spec["author"],
            "logo": "./assets/whale.svg",
            "keywords": spec["keywords"],
            "category": "integrations",
            "tags": spec["keywords"][:4],
            "rules": "./rules/",
            "skills": "./skills/",
            "mcpServers": "./.mcp.json",
        }
        cursor_mcp = {
            "mcpServers": {
                server_name: {
                    "type": "http",
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer ${{env:{token_var}}}"},
                }
            }
        }
        files = {
            f"{plugin_name}/.cursor-plugin/plugin.json": _json_bytes(cursor_plugin),
            f"{plugin_name}/.mcp.json": _json_bytes(cursor_mcp),
            f"{plugin_name}/rules/{plugin_name}.mdc": _cursor_rule_markdown(spec).encode("utf-8"),
            f"{plugin_name}/assets/whale.svg": svg_bytes,
            f"{plugin_name}/README.md": _host_readme("Cursor 插件", spec, mcp_url, token_doc_url).encode("utf-8"),
        }
        for skill_name, body in skills.items():
            files[f"{plugin_name}/skills/{skill_name}/SKILL.md"] = body.encode("utf-8")
        return files

    if target == "codex":
        marketplace = {
            "name": "bk-monitor-whale-marketplace",
            "interface": {"displayName": "蓝鲸监控小鲸插件"},
            "plugins": [
                {
                    "name": plugin_name,
                    "source": {"source": "local", "path": f"./plugins/{plugin_name}"},
                    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    "category": "Developer Tools",
                }
            ],
        }
        codex_plugin = {
            "name": plugin_name,
            "version": spec["version"],
            "description": spec["display_description"]["zh"],
            "author": spec["author"],
            "mcpServers": "./.mcp.json",
            "skills": "./skills/",
            "interface": {
                "displayName": spec["display_name"]["zh"],
                "shortDescription": spec["display_description"]["zh"][:72],
                "developerName": spec["author"]["name"],
                "category": "Developer Tools",
                "defaultPrompt": [p["zh"] for p in spec["quick_prompts"]],
                "logo": "./assets/whale.svg",
                "composerIcon": "./assets/whale.svg",
            },
        }
        codex_mcp = {
            "mcpServers": {
                server_name: {
                    "url": mcp_url,
                    "bearer_token_env_var": token_var,
                }
            }
        }
        prefix = f"plugins/{plugin_name}"
        files = {
            ".agents/plugins/marketplace.json": _json_bytes(marketplace),
            f"{prefix}/.codex-plugin/plugin.json": _json_bytes(codex_plugin),
            f"{prefix}/.mcp.json": _json_bytes(codex_mcp),
            f"{prefix}/assets/whale.svg": svg_bytes,
            f"{prefix}/README.md": _host_readme("Codex 插件", spec, mcp_url, token_doc_url).encode("utf-8"),
        }
        for skill_name, body in skills.items():
            files[f"{prefix}/skills/{skill_name}/SKILL.md"] = body.encode("utf-8")
        return files

    if target == "claude":
        claude_plugin = {
            "name": plugin_name,
            "version": spec["version"],
            "license": spec["license"],
            "description": spec["display_description"]["zh"],
            "author": spec["author"],
            "keywords": spec["keywords"],
            "userConfig": {
                token_var: {
                    "type": "string",
                    "title": "蓝鲸个人令牌（BKAUTH One Token）",
                    "description": f"打开 {token_doc_url} 申请 API 用途个人令牌后粘贴进来（不要带 Bearer 前缀）。",
                    "sensitive": True,
                }
            },
        }
        claude_mcp = {
            "mcpServers": {
                server_name: {
                    "type": "http",
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer ${{user_config.{token_var}}}"},
                }
            }
        }
        files = {
            f"{plugin_name}/.claude-plugin/plugin.json": _json_bytes(claude_plugin),
            f"{plugin_name}/.mcp.json": _json_bytes(claude_mcp),
            f"{plugin_name}/README.md": _host_readme("Claude Code 插件", spec, mcp_url, token_doc_url).encode("utf-8"),
        }
        for skill_name, body in skills.items():
            files[f"{plugin_name}/skills/{skill_name}/SKILL.md"] = body.encode("utf-8")
        return files

    raise ValueError(f"Unsupported build target: {target}")


def find_repo_root(start: Path) -> Path | None:
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def build_deterministic_zip_bytes(entries: dict[str, bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zf:
        for rel_name in sorted(entries.keys()):
            posix = PurePosixPath(rel_name)
            if posix.is_absolute() or ".." in posix.parts:
                raise ValueError(f"Unsafe archive entry path: {rel_name}")
            info = ZipInfo(filename=rel_name, date_time=DETERMINISTIC_ZIP_TIME)
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zf.writestr(info, entries[rel_name])
    payload = buf.getvalue()
    return payload, hashlib.sha256(payload).hexdigest()


def write_deterministic_zip(zip_path: Path, entries: dict[str, bytes]) -> str:
    payload, sha256_hex = build_deterministic_zip_bytes(entries)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.write_bytes(payload)
    return sha256_hex


def verify_archive_bytes(zip_name: str, payload: bytes, *, allow_domains: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    with ZipFile(io.BytesIO(payload)) as zf:
        names = zf.namelist()
        if len(names) != len(set(names)):
            errors.append(f"{zip_name}: duplicate archive entries")
        for info in zf.infolist():
            posix = PurePosixPath(info.filename)
            if posix.is_absolute() or ".." in posix.parts:
                errors.append(f"{info.filename}: unsafe path traversal")
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                errors.append(f"{info.filename}: symlink inside archive is forbidden")
                continue
            if _FORBIDDEN_ARCHIVE_PARTS.intersection(posix.parts):
                errors.append(f"{info.filename}: forbidden file in archive")
                continue
            data = zf.read(info)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                errors.append(f"{info.filename}: unexpected binary entry")
                continue
            errors.extend(scan_text_hygiene(f"{zip_name}:{info.filename}", text, allow_domains=allow_domains))
    return errors


def verify_archive(zip_path: Path, *, allow_domains: set[str] | None = None) -> list[str]:
    return verify_archive_bytes(zip_path.name, zip_path.read_bytes(), allow_domains=allow_domains)


def build_all(
    out_dir: Path,
    *,
    mcp_url: str | None = None,
    token_doc_url: str | None = None,
    environment: str = "",
    targets: tuple[str, ...] = ALL_TARGETS,
    plugin_root: Path = PLUGIN_ROOT,
) -> dict[str, dict[str, str]]:
    resolved_out = out_dir.resolve()
    resolved_plugin_root = plugin_root.resolve()
    if resolved_out == resolved_plugin_root or resolved_out.is_relative_to(resolved_plugin_root):
        raise ValueError(
            "Refusing to write build artifacts inside the plugin source directory; pick an external --out-dir"
        )
    repo_root = find_repo_root(resolved_plugin_root)
    if repo_root is not None and (resolved_out == repo_root or resolved_out.is_relative_to(repo_root)):
        raise ValueError(
            "Refusing to write build artifacts inside the Git repository or worktree; pick an external --out-dir"
        )

    source_errors = check_source_tree(plugin_root)
    if source_errors:
        raise ValueError("Source hygiene check failed:\n" + "\n".join(source_errors))

    spec = load_spec(plugin_root / "canonical")
    final_mcp_url = validate_https_url(mcp_url or spec["default_mcp_url"], field_name="mcp_url")
    final_token_doc = validate_https_url(token_doc_url or spec["default_token_doc_url"], field_name="token_doc_url")

    allow_domains = {
        (urlsplit(final_mcp_url).hostname or "").lower(),
        (urlsplit(final_token_doc).hostname or "").lower(),
    }
    skills = _canonical_skills(plugin_root / "canonical", spec, final_token_doc)
    svg_bytes = (plugin_root / "assets" / "whale.svg").read_bytes()

    staged: list[tuple[str, str, bytes, str]] = []
    manifest: dict[str, dict[str, str]] = {}
    for target in targets:
        entries = build_target_files(
            target,
            spec=spec,
            skills=skills,
            svg_bytes=svg_bytes,
            mcp_url=final_mcp_url,
            token_doc_url=final_token_doc,
            environment=environment,
        )
        zip_name = f"{spec['plugin_name']}-{target}.zip"
        payload, sha256_hex = build_deterministic_zip_bytes(entries)
        archive_errors = verify_archive_bytes(zip_name, payload, allow_domains=allow_domains)
        if archive_errors:
            raise ValueError(f"Built archive {zip_name} failed hygiene scan:\n" + "\n".join(archive_errors))
        staged.append((target, zip_name, payload, sha256_hex))

    resolved_out.mkdir(parents=True, exist_ok=True)
    for target, zip_name, payload, sha256_hex in staged:
        (resolved_out / zip_name).write_bytes(payload)
        manifest[target] = {"file": zip_name, "sha256": sha256_hex}

    checksums_path = resolved_out / "checksums.json"
    checksums_path.write_bytes(
        _json_bytes(
            {
                "plugin": spec["plugin_name"],
                "version": spec["version"],
                "environment": environment or "example",
                "targets": manifest,
            }
        )
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-source", action="store_true", help="Only validate canonical source hygiene")
    parser.add_argument("--out-dir", type=Path, help="Output directory outside the repository")
    parser.add_argument("--mcp-url", type=str, default="", help="Target APIGW Streamable HTTP MCP URL (https://...)")
    parser.add_argument("--token-doc-url", type=str, default="", help="Target BKAUTH personal token portal URL")
    parser.add_argument("--environment", type=str, default="", help="Optional environment label (e.g. prod/stage)")
    parser.add_argument(
        "--targets",
        nargs="+",
        choices=ALL_TARGETS,
        default=list(ALL_TARGETS),
        help="Target host packages to build",
    )
    args = parser.parse_args(argv)

    if args.check_source:
        errors = check_source_tree(PLUGIN_ROOT)
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        print("OK: canonical source hygiene passed")
        return 0

    if not args.out_dir:
        parser.error("--out-dir is required unless --check-source is passed")

    manifest = build_all(
        args.out_dir,
        mcp_url=args.mcp_url or None,
        token_doc_url=args.token_doc_url or None,
        environment=args.environment,
        targets=tuple(args.targets),
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
