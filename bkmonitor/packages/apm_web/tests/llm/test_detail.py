"""Trace / Span 详情补充 llm_detail 的回归测试。"""

from __future__ import annotations

from copy import deepcopy
from unittest import TestCase, mock

from django.test import override_settings

from apm_web.llm.builders.detail import attach_llm_detail, prepare_llm_spans

DETAIL_MODULE = "apm_web.llm.builders.detail"


def raw_span(span_id: str, operation_name: str, *, service_name: str = "agent-service") -> dict:
    return {
        "trace_id": "a" * 32,
        "span_id": span_id,
        "parent_span_id": "",
        "span_name": f"{operation_name} demo",
        "start_time": 1_700_000_000_000_000,
        "end_time": 1_700_000_001_000_000,
        "elapsed_time": 1_000_000,
        "status": {"code": 1, "message": ""},
        "resource": {"service.name": service_name},
        "attributes": {"gen_ai.operation.name": operation_name},
        "events": [],
    }


def trace_tree(*span_ids: str) -> dict:
    return {"spans": [{"spanID": span_id} for span_id in span_ids]}


def entity_set(*llm_service_names: str) -> mock.Mock:
    return mock.Mock(
        service_names=list(llm_service_names),
        get_system=lambda service_name: {"is_support_llm": True, "product": "default"},
    )


class TraceErrorClassificationTests(TestCase):
    @override_settings(LLM_BIZ_LIST=[11])
    def error_cards(self, *operations: tuple[str, int]) -> list[dict]:
        from apm_web.trace.resources import TraceDetailResource

        spans = []
        for index, (operation, status) in enumerate(operations, start=1):
            span = raw_span(f"{index:016x}", operation)
            span.update(kind=1, trace_state="", links=[], parent_span_id=spans[0]["span_id"] if spans else "")
            span["status"]["code"] = status
            spans.append(span)
        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")),
            mock.patch(
                "apm_web.trace.resources.api.apm_api.query_trace_detail",
                return_value={"trace_data": spans, "relation_mapping": {}, "options": {}},
            ),
            mock.patch("apm_web.trace.diagram.config.DiagramConfigController.read", return_value=None),
        ):
            result = TraceDetailResource().request(
                {
                    "bk_biz_id": 11,
                    "app_name": "agent-app",
                    "trace_id": spans[0]["trace_id"],
                    "reduce_span_details": True,
                }
            )
        self.assertEqual(result["trace_info"]["error"], any(status == 2 for _, status in operations))
        return [card for card in result["span_classify"] if card["type"] == "error"]

    def test_trace_errors_split_into_model_and_other_calls(self):
        (error,) = self.error_cards(
            ("invoke_agent", 1), ("invoke_agent", 2), ("chat", 2), ("execute_tool", 2), ("execute_tool", 2), ("", 2)
        )
        self.assertEqual(error["name"], "总错误")
        self.assertEqual(error["count"], 5)
        self.assertEqual(error["filter_key"], "status.code")
        self.assertEqual(error["filter_value"], 2)
        model, other = error["children"]
        self.assertEqual(model["type"], "llm_error")
        self.assertEqual(model["name"], "模型执行错误")
        self.assertEqual(model["count"], 4)
        self.assertEqual(model["filter_key"], "llm_detail.span_type")
        self.assertEqual(model["filter_operator"], "in")
        self.assertEqual(model["filter_value"], ["AGENT", "LLM", "TOOL"])
        self.assertEqual(model["distribution"], {"AGENT": 1, "LLM": 1, "TOOL": 2})
        self.assertEqual(other["type"], "other_error")
        self.assertEqual(other["name"], "其他调用错误")
        self.assertEqual(other["count"], 1)
        self.assertEqual(other["filter_key"], model["filter_key"])
        self.assertEqual(other["filter_operator"], "not_in")
        self.assertEqual(other["filter_value"], model["filter_value"])

    def test_only_model_errors_keep_zero_other_count(self):
        (error,) = self.error_cards(("execute_tool", 2), ("", 1))
        model, other = error["children"]
        self.assertEqual(model["count"], 1)
        self.assertEqual(model["distribution"], {"AGENT": 0, "LLM": 0, "TOOL": 1})
        self.assertEqual(other["count"], 0)

    def test_successful_llm_trace_keeps_zero_error_counts(self):
        for operation in ("invoke_agent", "chat", "execute_tool"):
            with self.subTest(operation=operation):
                (error,) = self.error_cards((operation, 1))
                self.assertEqual(error["count"], 0)
                model, other = error["children"]
                self.assertEqual(model["count"], 0)
                self.assertEqual(model["distribution"], {"AGENT": 0, "LLM": 0, "TOOL": 0})
                self.assertEqual(other["count"], 0)

    def test_llm_trace_with_only_other_errors_keeps_model_count(self):
        (error,) = self.error_cards(("chat", 1), ("", 2))
        self.assertEqual(error["count"], 1)
        model, other = error["children"]
        self.assertEqual(model["count"], 0)
        self.assertEqual(other["count"], 1)

    def test_regular_trace_only_shows_clickable_total_on_error(self):
        (error,) = self.error_cards(("", 2))
        self.assertEqual(error["name"], "总错误")
        self.assertEqual(error["count"], 1)
        self.assertEqual(error["filter_key"], "status.code")
        self.assertEqual(error["filter_value"], 2)
        self.assertEqual(error["children"], [])
        self.assertEqual(self.error_cards(("", 1)), [])


class AttachLLMDetailTests(TestCase):
    @override_settings(LLM_BIZ_LIST=[11])
    def test_trace_topology_failure_is_not_retried_by_lazy_helpers(self):
        from apm_web.trace.resources import TraceDetailResource

        source = raw_span("1" * 16, "chat")
        source.update({"kind": 1, "trace_state": "", "links": []})
        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet", side_effect=ValueError("topology unavailable")) as topology,
            mock.patch(
                "apm_web.trace.resources.api.apm_api.query_trace_detail",
                return_value={"trace_data": [source], "relation_mapping": {}, "options": {}},
            ),
            mock.patch("apm_web.trace.diagram.config.DiagramConfigController.read", return_value=None),
        ):
            serializer = TraceDetailResource.RequestSerializer(
                data={"bk_biz_id": 11, "app_name": "agent-app", "trace_id": source["trace_id"]}
            )
            serializer.is_valid(raise_exception=True)
            result = TraceDetailResource().perform_request(serializer.validated_data)
        topology.assert_called_once()
        self.assertEqual(len(result["trace_tree"]["spans"]), 1)
        self.assertNotIn("lazy", result["trace_tree"]["spans"][0])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_span_endpoint_returns_repaired_json_and_estimated_usage_without_changing_origin(self):
        from apm_web.trace.resources import SpanDetailResource

        source = raw_span("1" * 16, "chat")
        source.update({"kind": 1, "trace_state": "", "links": []})
        source["attributes"].update(
            {
                "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"修复后的输入',
                "gen_ai.output.messages": '[{"role":"assistant","parts":[{"type":"text","content":"修复后的输出',
            }
        )
        original = deepcopy(source)
        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")),
            mock.patch("apm_web.trace.resources.api.apm_api.query_span_detail", return_value=source),
        ):
            result = SpanDetailResource().perform_request(
                {"bk_biz_id": 11, "app_name": "agent-app", "span_id": source["span_id"]}
            )
        detail = result["trace_tree"]["spans"][0]["llm_detail"]
        self.assertNotIn("estimated_token_fields", detail)
        for side, expected in (("input", "修复后的输入"), ("output", "修复后的输出")):
            self.assertEqual(detail["attributes"][f"gen_ai.{side}.messages"][0]["parts"][0]["content"], expected)
            root = next(node for node in detail["token_matrix"]["nodes"] if node["id"] == side)
            self.assertGreater(root["value"], 0)
            self.assertNotIn(f"gen_ai.usage.{side}_tokens", detail["attributes"])
        self.assertTrue(all(set(category) == {"key", "label", "tokens"} for category in detail["token_categories"]))
        self.assertEqual(result["origin_data"]["attributes"], original["attributes"])
        self.assertEqual(source, original)

    @override_settings(LLM_BIZ_LIST=[11])
    def test_trace_resource_is_lean_and_span_resource_returns_complete_content(self):
        import json

        from django.core.serializers.json import DjangoJSONEncoder

        from apm_web.trace.resources import SpanDetailResource, TraceDetailResource

        source = raw_span("1" * 16, "chat")
        source.update({"kind": 1, "trace_state": "", "links": []})
        text = "大正文🦋" * 100_000
        source["attributes"]["gen_ai.input.messages"] = [{"role": "user", "parts": [{"type": "text", "content": text}]}]
        source["attributes"]["gen_ai.output.messages"] = [
            {"role": "assistant", "parts": [{"type": "text", "content": text}]}
        ]
        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")) as topology,
            mock.patch(
                "apm_web.trace.resources.api.apm_api.query_trace_detail",
                return_value={"trace_data": [source], "relation_mapping": {}, "options": {}},
            ),
            mock.patch("apm_web.trace.resources.api.apm_api.query_span_detail", return_value=source),
            mock.patch("apm_web.trace.diagram.config.DiagramConfigController.read", return_value=None),
        ):
            serializer = TraceDetailResource.RequestSerializer(
                data={"bk_biz_id": 11, "app_name": "agent-app", "trace_id": source["trace_id"]}
            )
            serializer.is_valid(raise_exception=True)
            trace = TraceDetailResource().perform_request(serializer.validated_data)
            topology.assert_called_once()
            detail = SpanDetailResource().perform_request(
                {"bk_biz_id": 11, "app_name": "agent-app", "span_id": source["span_id"]}
            )
        payload = json.dumps(trace, cls=DjangoJSONEncoder, ensure_ascii=False)
        self.assertLess(len(payload), 20_000)
        self.assertNotIn("gen_ai.input.messages", payload)
        self.assertNotIn(text[:1000], payload)
        self.assertNotIn("lazy", trace["trace_tree"]["spans"][0])
        self.assertEqual(trace["trace_tree"]["spans"][0]["attributes"], [])
        self.assertEqual(
            detail["origin_data"]["attributes"]["gen_ai.input.messages"], source["attributes"]["gen_ai.input.messages"]
        )
        self.assertEqual(
            detail["trace_tree"]["spans"][0]["llm_detail"]["attributes"]["gen_ai.input.messages"],
            source["attributes"]["gen_ai.input.messages"],
        )

    @override_settings(LLM_BIZ_LIST=[11])
    def test_lazy_trace_removes_all_copies_of_content_and_span_detail_stays_complete(self):
        import json

        original = raw_span("1" * 16, "chat")
        original["attributes"]["gen_ai.input.messages"] = [
            {"role": "user", "parts": [{"type": "text", "content": "大输入" * 100_000}]}
        ]
        original["attributes"]["gen_ai.output.messages"] = [
            {"role": "assistant", "parts": [{"type": "text", "content": "大输出" * 100_000}]}
        ]
        tree = trace_tree("1" * 16)
        with mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")):
            reduced = prepare_llm_spans(11, "agent-app", [original])
            attach_llm_detail(11, "agent-app", tree, reduced, compact=True)
            complete = trace_tree("1" * 16)
            attach_llm_detail(11, "agent-app", complete, [original])

        self.assertLess(len(json.dumps({"raw": reduced, "tree": tree})), 1000)
        self.assertEqual(tree["spans"][0]["llm_detail"], {"span_type": "LLM"})
        self.assertNotIn("lazy", tree["spans"][0])
        self.assertIn("gen_ai.input.messages", original["attributes"])
        self.assertEqual(
            complete["spans"][0]["llm_detail"]["attributes"]["gen_ai.input.messages"],
            original["attributes"]["gen_ai.input.messages"],
        )
        self.assertNotIn("lazy", complete["spans"][0])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_langfuse_lazy_classification_does_not_parse_large_input(self):
        source = raw_span("1" * 16, "")
        source["attributes"] = {
            "langfuse.observation.type": "generation",
            "langfuse.observation.input": "输入" * 1_000_000,
        }
        topology = entity_set("agent-service")
        topology.get_system = lambda _: {"is_support_llm": True, "product": "langfuse"}
        with mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=topology):
            result = prepare_llm_spans(11, "agent-app", [source])
        self.assertEqual(result[0]["llm_detail"]["span_type"], "LLM")
        self.assertNotIn("langfuse.observation.input", result[0]["attributes"])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_dynamic_product_trace_uses_same_compact_path(self):
        source = raw_span("1" * 16, "chat")
        source["attributes"]["gen_ai.prompts.0.content"] = "keep me"
        topology = entity_set("agent-service")
        topology.get_system = lambda _: {"is_support_llm": True, "product": "agentlens"}
        with mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=topology):
            result = prepare_llm_spans(11, "agent-app", [source])
        self.assertEqual(result[0]["llm_detail"], {"span_type": "LLM"})
        self.assertNotIn("gen_ai.prompts.0.content", result[0]["attributes"])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_partial_aidev_and_galileo_spans_use_normal_adapter_and_compact_details(self):
        for product, attributes in [
            ("aidev", {"llm.request.type": "chat", "llm.input": "large input"}),
            ("galileo", {"gen_ai.operation.name": "chat", "gen_ai.input.messages": "large input"}),
        ]:
            with self.subTest(product=product):
                source = raw_span("1" * 16, "")
                source["attributes"] = attributes
                topology = entity_set("agent-service")
                topology.get_system = lambda _, product=product: {"is_support_llm": True, "product": product}
                result = prepare_llm_spans(11, "agent-app", [source], entity_set=topology)
                tree = trace_tree(source["span_id"])
                attach_llm_detail(11, "agent-app", tree, result, compact=True, entity_set=topology)
                self.assertEqual(tree["spans"][0]["llm_detail"], {"span_type": "LLM"})
                self.assertNotIn("lazy", result[0])
                self.assertNotIn("large input", str(result[0]))

    @override_settings(LLM_BIZ_LIST=[11])
    def test_attaches_span_type_to_matching_waterfall_spans(self):
        tree = trace_tree("1" * 16, "2" * 16)
        spans = [raw_span("1" * 16, "invoke_agent"), raw_span("2" * 16, "execute_tool")]

        with mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")):
            attach_llm_detail(11, "agent-app", tree, spans)

        self.assertEqual([span["llm_detail"]["span_type"] for span in tree["spans"]], ["AGENT", "TOOL"])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_skips_unclassified_and_non_llm_spans(self):
        tree = trace_tree("1" * 16, "2" * 16)
        spans = [
            # 暂不支持的语义层级
            raw_span("1" * 16, "retrieval"),
            # 非 LLM 服务
            raw_span("2" * 16, "chat", service_name="other-service"),
        ]

        with mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")):
            attach_llm_detail(11, "agent-app", tree, spans)

        self.assertNotIn("llm_detail", tree["spans"][0])
        self.assertNotIn("llm_detail", tree["spans"][1])

    @override_settings(LLM_BIZ_LIST=[22])
    def test_grayscale_gate_skips_topology_query(self):
        tree = trace_tree("1" * 16)

        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet") as entity_set_cls,
            mock.patch(f"{DETAIL_MODULE}.logger") as logger,
        ):
            attach_llm_detail(11, "agent-app", tree, [raw_span("1" * 16, "invoke_agent")])

        entity_set_cls.assert_not_called()
        logger.info.assert_not_called()
        self.assertNotIn("llm_detail", tree["spans"][0])

    @override_settings(LLM_BIZ_LIST=[11])
    def test_logs_biz_app_and_username(self):
        tree = trace_tree("1" * 16)

        with (
            mock.patch(f"{DETAIL_MODULE}.EntitySet", return_value=entity_set("agent-service")),
            mock.patch(f"{DETAIL_MODULE}.get_request_username", return_value="alice"),
            mock.patch(f"{DETAIL_MODULE}.logger") as logger,
        ):
            attach_llm_detail(11, "agent-app", tree, [raw_span("1" * 16, "invoke_agent")])

        logger.info.assert_called_once_with(
            "[LLM] attach_detail bk_biz_id=%s app_name=%s username=%s",
            11,
            "agent-app",
            "alice",
        )

    @override_settings(LLM_BIZ_LIST=[11])
    def test_topology_failure_does_not_break_detail(self):
        tree = trace_tree("1" * 16)

        with mock.patch(f"{DETAIL_MODULE}.EntitySet", side_effect=ValueError("topo unavailable")):
            attach_llm_detail(11, "agent-app", tree, [raw_span("1" * 16, "invoke_agent")])

        self.assertNotIn("llm_detail", tree["spans"][0])
