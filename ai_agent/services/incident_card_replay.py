"""Validate linked alert panels without republishing a historical answer."""

import logging
from copy import deepcopy
from functools import lru_cache

logger = logging.getLogger("ai_whale")
PANELS = {"alert_dimension", "alert_trace", "alert_log", "alert_event"}
SCOPES = {"alert_log": ("search_logs", "index_set_id"), "alert_trace": ("search_spans", "app_name")}


def _resource_allowed(user, biz, kind, context):
    from ai_agent.services.observability_tools import inprocess_request_scope
    from kernel_api.unified_mcp.permissions import session_permission_state
    from kernel_api.unified_mcp.registry import get_tool_registry

    if kind not in SCOPES:
        return True
    name, key = SCOPES[kind]
    resource = context.get(key)
    if key == "index_set_id":
        if type(resource) is not int or resource <= 0:
            return False
    elif not isinstance(resource, str) or not resource or resource != resource.strip():
        return False
    with inprocess_request_scope(user, biz) as request:
        decision = session_permission_state(
            get_tool_registry().get(name), request, biz, {key: resource}, native_only=True
        )
        return decision.get("state") == "granted" and decision.get("authorization_source") == "native"


def _read_member(username, tenant, biz, alert_id):
    """Only read an existing result. No manual submission, live queries or model fallback."""
    from ai_agent.services.alert_diagnosis_cards import _fetch_standalone_alert_analysis
    from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope

    try:
        user = capture_user_context()
        if not user or user.tenant_id != tenant or user.username != username:
            return {}

        def resource_permission(tool, scope):
            for kind, (name, _) in SCOPES.items():
                if name == tool and _resource_allowed(user, biz, kind, scope):
                    return "granted"
            return "permission_denied"

        with inprocess_request_scope(user, biz):
            result = _fetch_standalone_alert_analysis(
                username=username,
                bk_biz_id=biz,
                alert_id=alert_id,
                components=["report"],
                resource_permission=resource_permission,
            )
        if (
            result.get("status") != "ready"
            or result.get("source_type") != "incident_analysis"
            or result.get("is_mock") is not False
            or not result["summary"].get("incident_id")
            or not result["summary"].get("workspace_version_id")
        ):
            return {}
        return {
            "summary": result["summary"],
            "panels": {card["card_type"]: card for card in result["cards"] if card["card_type"] in PANELS},
        }
    except Exception as exc:
        logger.info("Linked report unavailable for replay: %s", type(exc).__name__)
        return {}


def _matches(record, card, summary):
    # A legacy publication has no revision binding. Compare the full rendered panel,
    # including its resource and summary. Never insert today's data into an old turn.
    from ai_agent.services.card_interactions import decorate_trusted_card_data
    from ai_agent.services.generative_ui import build_card_spec, resolve_component_name

    kind = record["card_type"]
    if not card or card["card_type"] != kind:
        return False
    if kind in SCOPES:
        key = SCOPES[kind][1]
        if card.get("query_context", {}).get(key) != record["query_context"].get(key):
            return False
    data = decorate_trusted_card_data(
        kind,
        card["data"],
        bk_biz_id=record["bk_biz_id"],
        time_window=record["query_context"].get("alert_window"),
        query_context=card.get("query_context"),
        diagnosis_summary=summary,
        source_alert_id=record["source_alert_id"],
    )
    prefix = "alert" if record["component"] == resolve_component_name(kind, prefix="alert") else "whale"
    expected = build_card_spec(kind, data, block_id=record["block_id"], prefix=prefix)
    if record["spec"] == expected:
        return True
    # Older cards lack the contextual actions. Require an exact match with that renderer too.
    legacy = decorate_trusted_card_data(kind, card["data"], bk_biz_id=record["bk_biz_id"])
    return record["spec"] == build_card_spec(kind, legacy, block_id=record["block_id"], prefix=prefix)


def _verified_spec(record):
    from ai_agent.services.generative_ui import compute_spec_digest

    def matches(spec):
        return (
            compute_spec_digest(
                record["card_type"],
                spec,
                source_alert_id=record["source_alert_id"],
                query_context=record["query_context"],
            )
            == record["content_digest"]
        )

    spec = record["spec"]
    if matches(spec):
        return spec
    if record["card_type"] != "alert_dimension":
        return None
    # Storage may round-trip a whole-valued float as an integer. Restore only
    # the projection's score type and require the original digest again.
    restored = deepcopy(spec)
    for item in restored["elements"][restored["root"]]["props"]["data"]["items"]:
        score = item.get("score")
        if type(score) is int and abs(score) <= 2**53:
            item["score"] = float(score)
    return restored if matches(restored) else None


class IncidentCardReplay:
    """Request-local cache only. Neither evidence nor authorization crosses readers."""

    def __init__(self, can_replay):
        self.denied = False
        self._verified_scopes = {}
        self.can_replay = can_replay
        self.read_member = lru_cache(maxsize=32)(_read_member)

    def retained_scope(self, conclusion, text):
        """Retain only the canonical link to this exact authorized turn and version."""
        from ai_agent.services.direct_diagnosis import _scope_reply

        if not conclusion or not text or not conclusion.get("turn_id"):
            return ""
        summary = self._verified_scopes.get((conclusion["turn_id"], conclusion.get("source_alert_id")))
        if not summary:
            return ""
        try:
            canonical = _scope_reply(
                {
                    "source_type": "incident_analysis",
                    "bk_biz_id": conclusion["bk_biz_id"],
                    "evidence_summary": summary,
                }
            )
        except (KeyError, ValueError, TypeError):
            return ""
        return canonical if text.strip() == canonical else ""

    def verified(self, record):
        from ai_agent.services.observability_tools import capture_user_context

        try:
            context = record["query_context"]
            aid, kind = record["source_alert_id"], record["card_type"]
            username, tenant, biz = record["username"], record["tenant_id"], record["bk_biz_id"]
            if not tenant or not aid or not aid.isascii() or not aid.isdigit() or biz in (None, 0, -1, -2):
                return None
            spec = _verified_spec(record)
            if spec is None or context.get("is_mock") or not context.get("requires_incident_view"):
                return None
            record = {**record, "spec": spec}
            user = capture_user_context()
            if not user or user.username != username or user.tenant_id != tenant:
                return None
            if not self.can_replay(username, biz, tenant, True) or not _resource_allowed(user, biz, kind, context):
                self.denied = True
                return None
            # Only the trusted Workspace projection writes this binding at publication.
            if "member_evidence" in context:
                binding = context["member_evidence"]
                if not (
                    context.get("trusted_trace_source") == "alert_diagnosis"
                    and binding["alert_id"] == aid
                    and isinstance(binding["incident_id"], str)
                    and binding["incident_id"].isascii()
                    and binding["incident_id"].isdigit()
                    and int(binding["incident_id"]) > 0
                    and type(binding["workspace_version_id"]) is int
                    and binding["workspace_version_id"] > 0
                ):
                    return None
                return record
            member = self.read_member(username, tenant, biz, aid)
            if not member:
                return None
            self._verified_scopes[(record["turn_id"], aid)] = member["summary"]
            if _matches(record, member["panels"].get(kind), member["summary"]):
                return record
            self._on_mismatch(record)
            return None
        except Exception as exc:
            logger.info("Skip unverified linked panel: %s", type(exc).__name__)
            return None

    def _on_mismatch(self, record):
        """Only the Web authorization pass needs the original IAM scope."""


class WebPanelCheck(IncidentCardReplay):
    """Only a verified legacy mismatch can supply metadata for the full turn IAM check."""

    def __init__(self, username, tenant_id, biz):
        from ai_agent.services.generative_ui import _can_replay_diagnosis

        super().__init__(lru_cache(maxsize=8)(_can_replay_diagnosis))
        self.scope = (username, tenant_id, biz)
        self.mismatch = None
        self.cards_only = {}

    def _on_mismatch(self, record):
        self.mismatch = record

    def retain_cards(self, rows, artifacts, message_id):
        from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, strip_generative_ui_fences

        conclusions = [a for a in artifacts if a["card_type"] == "alert_conclusion"]
        if len(conclusions) != 1 or not message_id:
            return
        conclusion = conclusions[0]
        aid = conclusion["source_alert_id"]
        if not aid or any(
            a["source_alert_id"] != aid
            or not a.get("query_context", {}).get("requires_incident_view")
            or a["card_type"] not in PANELS | {"alert_conclusion"}
            for a in artifacts
        ):
            return
        final = rows[-1]
        if final.get("role") not in ("assistant", "ai") or final.get("id") is None:
            return
        text = strip_generative_ui_fences(final.get("content") or "")
        # A later conclusion-only turn may inherit a stale dependency. Check its own
        # report revision independently before preserving the canonical link.
        key = (conclusion["turn_id"], aid)
        if key not in self._verified_scopes:
            self._verified_scopes[key] = self.read_member(*self.scope, aid).get("summary")
        # Rebuild only the bound references. No prose, tool responses, or inherited suggestions.
        refs = [
            {"publication_id": a["publication_id"], "card_type": a["card_type"]}
            for a in artifacts
            if not a.get("_stale_panel")
        ]
        self.cards_only[id(final)] = {
            "role": final["role"],
            "id": final["id"],
            "status": "complete",
            "content": self.retained_scope({**conclusion, "bk_biz_id": self.scope[2]}, text),
            "property": {"turn_id": conclusion["turn_id"], "extra": {GENERATIVE_UI_EXTRA_KEY: refs}},
        }
