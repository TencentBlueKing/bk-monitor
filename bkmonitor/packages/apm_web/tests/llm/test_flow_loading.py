"""执行线渐进加载与大正文预览回归。"""

import json
from copy import deepcopy
from unittest import TestCase, mock

from apm_web.llm.adapter.utils import CONTENT_FIELDS
from apm_web.llm.resources import ListFlowsResource, ListTracesResource
from apm_web.llm.tokens import TokenCounter


class FlowLoadingTests(TestCase):
    def setUp(self):
        self.topology = mock.Mock(service_names=["agent-service"])
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "default"}
        self.enterContext(mock.patch("apm_web.llm.resources.EntitySet", return_value=self.topology))
        self.enterContext(mock.patch("apm_web.llm.resources.Application.objects.get"))
        self.query = mock.Mock()
        self.enterContext(mock.patch("apm_web.llm.resources.get_query", return_value=self.query))
        self.source = {
            "trace_id": "trace-1",
            "span_id": "span-1",
            "parent_span_id": "",
            "span_name": "chat",
            "start_time": 1,
            "end_time": 2,
            "elapsed_time": 1,
            "status": {"code": 1},
            "resource": {"service.name": "agent-service"},
            "attributes": {
                "gen_ai.operation.name": "chat",
                "gen_ai.conversation.id": "conversation-1",
                "user.id": "alice",
                "gen_ai.usage.input_tokens": 37,
                "gen_ai.usage.output_tokens": 9,
                "gen_ai.input.messages": [{"role": "user", "parts": [{"type": "text", "content": "问题"}]}],
                "gen_ai.output.messages": [{"role": "assistant", "parts": [{"type": "text", "content": "回答"}]}],
            },
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [self.source]

    def request(self, **parameters):
        return ListFlowsResource().request(
            {"bk_biz_id": 11, "app_name": "demo", "group_field": "trace_id", "group_id": "trace-1", **parameters}
        )

    def test_main_answer_overrides_tool_error_in_all_flow_modes(self):
        self.source["attributes"]["gen_ai.operation.name"] = "invoke_agent"
        tool = {
            **self.source,
            "span_id": "tool",
            "parent_span_id": "span-1",
            "attributes": {"gen_ai.operation.name": "execute_tool"},
            "status": {"code": 2},
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [self.source, tool]
        for product in ("default", "aidev", "galileo"):
            self.topology.get_system.return_value = {"is_support_llm": True, "product": product}
            for options in ({}, {"input_output_preview": True}, {"include_input_output": False}):
                with self.subTest(product=product, options=options):
                    self.query.query_by_group_ids.reset_mock()
                    trace = self.request(**options)["traces"][0]
                    self.assertEqual(
                        self.query.query_by_group_ids.call_count,
                        2 if options.get("include_input_output") is False else 1,
                    )
                    self.assertEqual(trace["status"], "success")
                    self.assertEqual(trace["flow"][0]["childs"][0]["status"]["code"], 2)
                    if options.get("include_input_output") is False:
                        fields = self.query.query_by_group_ids.call_args.kwargs["fields"]
                        self.assertIn("attributes.gen_ai.output.messages", fields)
                        self.assertEqual(trace["output"], "")
                        self.assertNotIn("gen_ai.output.messages", trace["flow"][0]["attributes"])

    def test_structure_only_loads_main_output_by_trace_and_span_id(self):
        from django.db.models import Q

        for product, attrs, key in (
            ("default", {"gen_ai.operation.name": "invoke_agent"}, "gen_ai.output.messages"),
            (
                "langfuse",
                {"langfuse.observation.type": "span", "langfuse.internal.is_app_root": True},
                "langfuse.observation.output",
            ),
        ):
            with self.subTest(product=product):
                self.topology.get_system.return_value = {"is_support_llm": True, "product": product}
                root = {**self.source, "attributes": attrs}
                child = {**root, "span_id": "child", "parent_span_id": "span-1", "status": {"code": 2}}
                answer = "回答" if product == "langfuse" else self.source["attributes"][key]
                row = {"trace_id": "trace-1", "span_id": "span-1", "attributes": {key: answer}}
                query = self.query.query_by_group_ids
                query.reset_mock()
                query.side_effect = [[child, root], [row]]
                trace = self.request(include_input_output=False)["traces"][0]
                structure, output = query.call_args_list
                self.assertNotIn("attributes.gen_ai.output.messages", structure.kwargs["fields"])
                self.assertNotIn("attributes.langfuse.observation.output", structure.kwargs["fields"])
                self.assertEqual(output.kwargs["group_field"], "span_id")
                self.assertEqual(output.kwargs["group_ids"], ["span-1"])
                self.assertEqual(output.kwargs["extra_filter"], Q(trace_id__eq=["trace-1"]))
                self.assertEqual(output.kwargs["limit"], 1)
                self.assertIn(f"attributes.{key}", output.kwargs["fields"])
                self.assertEqual(trace["status"], "success")
                self.assertEqual(trace["output"], "")
                self.assertNotIn(key, root["attributes"])
                self.assertNotIn("gen_ai.output.messages", trace["flow"][0]["attributes"])

    def test_structure_keeps_original_error_when_main_output_unavailable(self):
        root = {**self.source, "status": {"code": 2}, "attributes": {"gen_ai.operation.name": "invoke_agent"}}
        for output in ([], [{**self.source, "trace_id": "other"}], TimeoutError()):
            with self.subTest(output=output), mock.patch("apm_web.llm.resources.logger") as logger:
                self.query.query_by_group_ids.side_effect = [[root], output]
                trace = self.request(include_input_output=False)["traces"][0]
                self.assertEqual(trace["status"], "error")
                self.assertEqual(trace["flow"][0]["span_id"], "span-1")
                self.assertEqual(logger.warning.called, isinstance(output, TimeoutError))

    def test_langfuse_root_recovers_tool_error_in_all_flow_modes(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        root = {
            **self.source,
            "attributes": {
                "langfuse.observation.type": "span",
                "langfuse.internal.is_app_root": True,
                "langfuse.observation.output": "回答",
            },
        }
        tool = {
            **self.source,
            "span_id": "tool",
            "parent_span_id": "span-1",
            "attributes": {"langfuse.observation.type": "tool"},
            "status": {"code": 2},
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [root, tool]
        for options in ({}, {"input_output_preview": True}, {"include_input_output": False}):
            with self.subTest(options=options):
                trace = self.request(**options)["traces"][0]
                self.assertEqual(trace["status"], "success")
                self.assertEqual(trace["flow"][0]["childs"][0]["status"]["code"], 2)
                if options.get("include_input_output") is False:
                    fields = self.query.query_by_group_ids.call_args.kwargs["fields"]
                    self.assertIn("attributes.langfuse.observation.output", fields)
                    self.assertEqual(trace["output"], "")
                    self.assertNotIn("gen_ai.output.messages", trace["flow"][0]["attributes"])

        ListFlowsResource.build_trace_flow(
            11, "demo", "trace-1", self.topology, include_input_output=False, include_status=False
        )
        fields = self.query.query_by_group_ids.call_args.kwargs["fields"]
        self.assertNotIn("attributes.langfuse.observation.output", fields)
        self.assertNotIn("attributes.gen_ai.output.messages", fields)

    def test_langfuse_only_confirmed_root_answers_override_errors(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        root = self.source
        root["attributes"] = {"langfuse.observation.type": "span", "langfuse.internal.is_app_root": True}
        child = {
            **root,
            "span_id": "child",
            "parent_span_id": "span-1",
            "end_time": 3,
            "attributes": {
                "langfuse.observation.type": "generation",
                "langfuse.observation.output": "模型中间结果",
            },
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [root, child]
        for code, output, child_code, expected in (
            (2, "错误信息", 1, "error"),
            (1, "", 1, "success"),
            (1, " ", 2, "error"),
            (1, None, 2, "error"),
            (1, "null", 2, "error"),
            (0, "回答", 2, "error"),
            (1, '{"error":"failed"}', 2, "error"),
            (1, '{"role":"assistant","content":', 2, "error"),
            (1, [{"role": "assistant", "content": "回答"}], 2, "success"),
            (1, {"role": "assistant", "content": "调用", "finish_reason": "tool_calls"}, 2, "error"),
            (1, {"role": "assistant", "content": "调用", "tool_calls": [{"name": "search"}]}, 2, "error"),
            (1, [{"role": "assistant", "content": "历史"}, {"role": "assistant", "content": ""}], 2, "error"),
            (1, {"role": "assistant", "content": [{"type": "thinking", "thinking": "思考"}]}, 2, "error"),
            (
                1,
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "调用"}, {"type": "tool_use", "name": "search"}],
                },
                2,
                "error",
            ),
        ):
            with self.subTest(code=code, output=output, child_code=child_code):
                root["status"] = {"code": code}
                root["attributes"]["langfuse.observation.output"] = output
                child["status"] = {"code": child_code}
                self.assertEqual(self.request()["traces"][0]["status"], expected)

    def test_langfuse_root_uses_normalized_parts_once_before_trimming(self):
        from apm_web.llm.adapter import adapter_langfuse

        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        text = {"type": "text", "text": "回答"}
        output = json.dumps({"role": "assistant", "content": [text]})
        self.source.update(end_time=3, elapsed_time=2)
        self.source["attributes"] = {
            "langfuse.observation.type": "span",
            "langfuse.internal.is_app_root": True,
            "langfuse.observation.output": output,
        }
        child = {
            **self.source,
            "span_id": "child",
            "parent_span_id": "span-1",
            "end_time": 2,
            "elapsed_time": 1,
            "attributes": {"langfuse.observation.type": "generation", "langfuse.observation.output": "中间结果"},
            "status": {"code": 2},
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [self.source, child]
        for options in ({}, {"input_output_preview": True}, {"include_input_output": False}):
            with (
                self.subTest(options=options),
                mock.patch.object(adapter_langfuse, "_parse", wraps=adapter_langfuse._parse) as parse,
            ):
                trace = self.request(**options)["traces"][0]
                self.assertEqual(trace["status"], "success")
                self.assertEqual(parse.call_args_list.count(mock.call(output)), 1)
                self.assertNotIn("_display_only", trace["flow"][0])
                if options.get("include_input_output") is False:
                    self.assertNotIn(mock.call("中间结果"), parse.call_args_list)
                    self.assertEqual(trace["output"], "")
                else:
                    self.assertEqual(trace["output"], "回答")

    def test_langfuse_same_end_time_child_answer_cannot_recover_empty_root(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        self.source["attributes"] = {"langfuse.observation.type": "span", "langfuse.internal.is_app_root": True}
        child = {
            **self.source,
            "span_id": "child",
            "parent_span_id": "span-1",
            "attributes": {"langfuse.observation.type": "generation", "langfuse.observation.output": "中间结果"},
            "status": {"code": 2},
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [self.source, child]
        self.assertEqual(self.request()["traces"][0]["status"], "error")

    def test_langfuse_root_event_cannot_override_failed_agent(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        attrs = {"langfuse.internal.is_app_root": True, "langfuse.observation.type": "span"}
        root = {**self.source, "attributes": attrs, "status": {"code": 2}}
        event = {
            **self.source,
            "span_id": "event",
            "end_time": 3,
            "attributes": {**attrs, "langfuse.observation.type": "event", "langfuse.observation.output": "事件"},
        }
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [root, event]
        self.assertEqual(self.request()["traces"][0]["status"], "error")

    def test_langfuse_session_uses_last_root_and_keeps_empty_output(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        attrs = {"langfuse.observation.type": "span", "langfuse.internal.is_app_root": True}
        self._assert_session_rounds(
            "attributes.session.id",
            answered_attrs={**attrs, "langfuse.observation.output": "回答"},
            aborted_attrs=attrs,
        )
        for call in self.query.query_trace_preview.call_args_list:
            self.assertIn(call.kwargs["sort"][0], ("start_time asc", "end_time desc"))

    def test_langfuse_list_reuses_root_when_child_ends_later(self):
        root = {
            **self.source,
            "attributes": {
                "langfuse.observation.type": "span",
                "langfuse.internal.is_app_root": True,
                "langfuse.observation.output": "回答",
            },
        }
        child = {
            **self.source,
            "span_id": "child",
            "end_time": 3,
            "attributes": {"langfuse.observation.type": "generation", "langfuse.observation.output": "中间结果"},
        }
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "langfuse"}
        self.query.query_trace_preview.side_effect = lambda ids, **kw: [
            child if kw["sort"][0] == "end_time desc" else root
        ]
        self.query.query_trace_errors.return_value = []
        item = next(
            ListTracesResource.iter_trace_items(
                bk_biz_id=11,
                app_name="demo",
                span_query=self.query,
                entity_set=self.topology,
                trace_ids=["trace-1"],
                product="langfuse",
                cal_types=(),
            )
        )
        self.assertEqual(self.query.query_trace_preview.call_count, 2)
        self.assertEqual((item["output"], item["end_time"]), ("回答", 2))

    def test_legacy_aidev_agent_does_not_override_span_error_after_conversion(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "aidev"}
        self.source["span_name"] = "agent.execution"
        self.source["attributes"].pop("gen_ai.operation.name")
        self.source["status"] = {"code": 2}
        trace = self.request()["traces"][0]
        self.assertEqual(trace["output"], "回答")
        self.assertEqual(trace["status"], "error")

    def test_aidev_session_preview_checks_original_output_before_trimming(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "aidev"}
        self.query.query_group_trace_list.return_value = [
            {"trace_id": "trace-1", "resource.service.name": "agent-service"}
        ]
        self.query.query_trace_errors.return_value = [{"trace_id": "trace-1"}]
        self.source["attributes"]["gen_ai.operation.name"] = "invoke_workflow"
        self.query.query_trace_preview.return_value = [self.source]
        with mock.patch("apm_web.llm.resources.LLMMetricGroup.handle", return_value=[]):
            result = ListFlowsResource().request(
                {
                    "bk_biz_id": 11,
                    "app_name": "demo",
                    "group_field": "attributes.gen_ai.conversation.id",
                    "group_id": "conversation-1",
                    "include_input_output": False,
                }
            )
        trace = result["traces"][0]
        self.assertEqual((trace["status"], trace["output"]), ("success", ""))
        self.assertEqual(self.query.query_trace_preview.call_count, 2)
        for call in self.query.query_trace_preview.call_args_list:
            self.assertIn("attributes.gen_ai.output.messages", call.kwargs["fields"])
        self.query.query_by_group_ids.assert_not_called()

    def test_missing_output_falls_back_to_span_status_but_explicit_empty_is_an_error(self):
        attrs = self.source["attributes"]
        attrs["gen_ai.operation.name"] = "invoke_agent"
        answer = json.dumps(attrs.pop("gen_ai.output.messages"))
        self.assertEqual(self.request()["traces"][0]["status"], "success")
        for empty in ("[]", [], "", "  "):
            with self.subTest(empty=empty):
                attrs["gen_ai.output.messages"] = empty
                trace = self.request()["traces"][0]
                self.assertEqual(trace["status"], "error")
                self.assertEqual(trace["flow"][0]["attributes"].get("gen_ai.output.messages"), empty or None)
        self.source["status"] = {"code": 2}
        attrs.pop("gen_ai.output.messages")
        self.assertEqual(self.request()["traces"][0]["status"], "error")
        attrs["gen_ai.output.messages"] = answer
        self.assertEqual(self.request()["traces"][0]["status"], "success")

    def test_standard_output_is_parsed_once_and_unknown_format_keeps_original_status(self):
        from apm_web.llm.adapter import utils

        attrs = self.source["attributes"]
        attrs["gen_ai.operation.name"] = "invoke_agent"
        output = json.dumps(attrs["gen_ai.output.messages"])
        attrs["gen_ai.output.messages"] = output
        self.source["status"] = {"code": 2}
        with mock.patch.object(utils, "safe_parse", wraps=utils.safe_parse) as parse:
            self.assertEqual(self.request(include_input_output=False)["traces"][0]["status"], "success")
            self.assertEqual(parse.call_args_list.count(mock.call(output)), 1)
        attrs["gen_ai.output.messages"] = "unknown"
        for code, expected in ((1, "success"), (2, "error")):
            self.source["status"] = {"code": code}
            self.assertEqual(self.request()["traces"][0]["status"], expected)

    def test_nested_agent_and_intermediate_messages_are_not_final_answers(self):
        child = {
            **self.source,
            "span_id": "child",
            "parent_span_id": "span-1",
            "end_time": 3,
            "attributes": {**self.source["attributes"], "gen_ai.operation.name": "invoke_agent"},
        }
        self.source["attributes"]["gen_ai.operation.name"] = "invoke_workflow"
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [child, self.source]
        text = {"type": "text", "content": "正文"}
        for parts in (
            [],
            [{"type": "text", "content": " "}],
            [{"type": "reasoning", "content": "思考"}],
            [text, {"type": "tool_call", "name": "search"}],
            [{"type": "tool_result", "result": "结果"}],
        ):
            with self.subTest(parts=parts):
                self.source["attributes"]["gen_ai.output.messages"] = [
                    {"role": "assistant", "parts": [text]},
                    {"role": "assistant", "parts": parts},
                ]
                self.assertEqual(self.request(input_output_preview=True)["traces"][0]["status"], "error")

    def test_session_uses_last_round_and_does_not_borrow_previous_answer(self):
        self._assert_standard_session_rounds("attributes.gen_ai.conversation.id")

    def test_aidev_session_uses_last_round_with_legacy_group_field(self):
        self.topology.get_system.return_value = {"is_support_llm": True, "product": "aidev"}
        self._assert_standard_session_rounds("attributes.agent.session.session_code")

    def _assert_standard_session_rounds(self, query_field):
        attrs = {**self.source["attributes"], "gen_ai.operation.name": "invoke_agent"}
        self._assert_session_rounds(
            query_field, answered_attrs=attrs, aborted_attrs={**attrs, "gen_ai.output.messages": "[]"}
        )

    def _assert_session_rounds(self, query_field, *, answered_attrs, aborted_attrs):
        self.query.query_group_list.return_value = ["session"]
        self.query.query_group_trace_list.return_value = [
            {"trace_id": trace_id, query_field: "session"} for trace_id in ("answered", "aborted")
        ]
        answered = {**self.source, "trace_id": "answered", "attributes": answered_attrs}
        aborted = {**self.source, "trace_id": "aborted", "attributes": aborted_attrs, "status": {"code": 2}}
        self.query.query_trace_errors.return_value = [{"trace_id": "answered"}, {"trace_id": "aborted"}]
        self.query.query_trace_preview.return_value = [answered, aborted]
        with mock.patch("apm_web.llm.resources.LLMMetricGroup.handle", return_value=[]) as metrics:
            for end, status, output in ((3, "error", ""), (1, "success", "回答")):
                aborted["end_time"] = end
                self.query.reset_mock()
                metrics.reset_mock()
                item = ListTracesResource().request(
                    {
                        "bk_biz_id": 11,
                        "app_name": "demo",
                        "service_name": "agent-service",
                        "start_time": 1,
                        "end_time": 5,
                        "group_field": "attributes.gen_ai.conversation.id",
                    }
                )["items"][0]
                self.assertEqual((item["status"], item["output"]), (status, output))
                self.assertEqual(
                    {c["trace_id"]: c["status"] for c in item["childs"]}, {"answered": "success", "aborted": "error"}
                )
                self.assertEqual(self.query.query_trace_preview.call_count, 2)
                self.query.query_trace_errors.assert_called_once()
                self.query.query_by_group_ids.assert_not_called()
                self.assertEqual(metrics.call_count, 2)

    def test_content_request_returns_matrix_without_another_query_and_structure_does_not_count(self):
        with mock.patch("apm_web.llm.tokens.TokenCounter", side_effect=AssertionError("should not count")):
            structure = self.request(include_input_output=False)
        self.assertNotIn("token_matrix", structure["traces"][0])
        self.query.query_by_group_ids.reset_mock()
        self.source["attributes"]["gen_ai.tool.definitions"] = [{"type": "function", "name": "search"}]
        result = self.request(include_input_output=True, input_output_preview=True)
        self.query.query_by_group_ids.assert_called_once()
        self.assertEqual(self.query.query_by_group_ids.call_args.kwargs["fields"], ())
        trace = result["traces"][0]
        self.assertEqual(trace["token_matrix"]["nodes"][0]["value"], 37)
        definitions = next(
            node for node in trace["token_matrix"]["nodes"][0]["children"] if node["id"] == "definitions"
        )
        self.assertGreater(definitions["value"], 0)
        self.assertNotIn("gen_ai.tool.definitions", trace["flow"][0]["attributes"])
        self.assertEqual(sum(c["tokens"] for c in trace["flow"][0]["token_categories"][:3]), 37)

    def test_missing_usage_only_affects_matrix_and_categories(self):
        self.source["attributes"].pop("gen_ai.usage.input_tokens")
        result = self.request(input_output_preview=True)
        trace = result["traces"][0]
        model = trace["flow"][0]
        self.assertEqual(trace["input_tokens"], 0)
        self.assertGreater(trace["token_matrix"]["nodes"][0]["value"], 0)
        self.assertEqual(
            sum(category["tokens"] for category in model["token_categories"][:3]),
            trace["token_matrix"]["nodes"][0]["value"],
        )
        self.assertNotIn("gen_ai.usage.input_tokens", model["attributes"])
        for item in (result, trace, model):
            self.assertNotIn("estimated_token_fields", item)
        self.assertNotIn("gen_ai.usage.input_tokens", self.source["attributes"])

    def test_content_loading_returns_repaired_json_without_filling_usage(self):
        attrs = self.source["attributes"]
        attrs.pop("gen_ai.usage.input_tokens")
        attrs.pop("gen_ai.usage.output_tokens")
        attrs["gen_ai.input.messages"] = '[{"role":"user","parts":[{"type":"text","content":"修复后的输入'
        attrs["gen_ai.output.messages"] = '[{"role":"assistant","parts":[{"type":"text","content":"修复后的输出'
        original = deepcopy(self.source)
        for preview in (False, True):
            with self.subTest(preview=preview):
                self.query.query_by_group_ids.reset_mock()
                result = self.request(include_input_output=True, input_output_preview=preview)
                self.query.query_by_group_ids.assert_called_once()
                trace = result["traces"][0]
                node = trace["flow"][0]
                for side, expected in (("input", "修复后的输入"), ("output", "修复后的输出")):
                    self.assertNotIn(f"gen_ai.usage.{side}_tokens", node["attributes"])
                    self.assertEqual(trace[f"{side}_tokens"], 0)
                    root = next(root for root in trace["token_matrix"]["nodes"] if root["id"] == side)
                    self.assertGreater(root["value"], 0)
                    if preview:
                        self.assertEqual(node[side], expected)
                    else:
                        self.assertEqual(
                            node["attributes"][f"gen_ai.{side}.messages"][0]["parts"][0]["content"], expected
                        )
                self.assertTrue(
                    all(set(category) == {"key", "label", "tokens"} for category in node["token_categories"])
                )
        self.assertEqual(self.source, original)

    def test_missing_llm_usage_does_not_add_estimated_usage_to_agent(self):
        model = deepcopy(self.source)
        model["parent_span_id"] = "tool"
        model["attributes"].pop("gen_ai.usage.input_tokens")
        tool = {**deepcopy(model), "span_id": "tool", "parent_span_id": "agent"}
        tool["attributes"] = {"gen_ai.operation.name": "execute_tool"}
        agent = {**deepcopy(model), "span_id": "agent", "parent_span_id": ""}
        agent["attributes"] = {"gen_ai.operation.name": "invoke_agent"}
        self.query.query_by_group_ids.side_effect = lambda **kwargs: [agent, tool, model]
        for reported in (None, 0):
            with self.subTest(reported=reported):
                if reported is not None:
                    agent["attributes"]["gen_ai.usage.input_tokens"] = reported
                result = self.request(input_output_preview=True)["traces"][0]["flow"][0]
                self.assertNotIn("estimated_token_fields", result)
                self.assertNotIn("estimated_token_fields", result["childs"][0])
                self.assertNotIn("gen_ai.usage.input_tokens", result["childs"][0]["childs"][0]["attributes"])
                if reported is None:
                    self.assertEqual(result["attributes"]["gen_ai.usage.input_tokens"], 0)
                else:
                    self.assertEqual(result["attributes"]["gen_ai.usage.input_tokens"], reported)

    def test_default_and_explicit_full_mode_preserve_complete_content(self):
        content = "完整正文" * 1000
        messages = [{"role": "user", "parts": [{"type": "text", "content": content}]}]
        self.source["attributes"]["gen_ai.input.messages"] = messages
        self.source["attributes"]["gen_ai.system_instructions"] = [{"type": "text", "content": content}]
        for parameters in ({}, {"include_input_output": True, "input_output_preview": False}):
            with self.subTest(parameters=parameters):
                node = self.request(**parameters)["traces"][0]["flow"][0]
                self.assertEqual(node["attributes"]["gen_ai.input.messages"], messages)
                self.assertEqual(
                    node["attributes"]["gen_ai.system_instructions"], [{"type": "text", "content": content}]
                )
                self.assertFalse(self.query.query_by_group_ids.call_args.kwargs["fields"])

    def test_structure_omits_content_but_preserves_metadata_and_statistics(self):
        result = self.request(include_input_output=False)
        fields = self.query.query_by_group_ids.call_args.kwargs["fields"]
        self.assertIn("attributes.gen_ai.usage.input_tokens", fields)
        self.assertNotIn("attributes", fields)
        self.assertNotIn("attributes.gen_ai.input.messages", fields)
        trace = result["traces"][0]
        self.assertEqual((trace["input_tokens"], trace["output_tokens"]), (37, 9))
        self.assertEqual((trace["conversation_id"], trace["user_id"]), ("conversation-1", "alice"))
        self.assertEqual(trace["input"], "")
        self.assertFalse(set(trace["flow"][0]["attributes"]) & set(CONTENT_FIELDS))
        self.assertIn("gen_ai.input.messages", self.source["attributes"])

    def test_default_full_mode_preserves_tool_arguments_and_results(self):
        arguments = {"path": "a" * 1000, "nested": {"limit": 20}}
        result = [{"data": "b" * 1000}, {"data": "second"}]
        name = "search"
        self.source["attributes"].update(
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": name,
                "gen_ai.tool.call.arguments": arguments,
                "gen_ai.tool.call.result": result,
            }
        )
        counter = TokenCounter("")
        expected = counter.count(name) + counter.count(arguments) + counter.count(result)
        for preview in (False, True):
            with self.subTest(preview=preview):
                trace = self.request(input_output_preview=preview)["traces"][0]
                node = trace["flow"][0]
                self.assertEqual(node["tokens"], expected)
                self.assertEqual(trace["total_tokens"], 0)
                self.assertEqual(trace["token_matrix"]["nodes"], [])
                if not preview:
                    self.assertEqual(node["attributes"]["gen_ai.tool.call.arguments"], arguments)
                    self.assertEqual(node["attributes"]["gen_ai.tool.call.result"], result)
        self.assertNotIn("tokens", self.request(include_input_output=False)["traces"][0]["flow"][0])
        self.assertNotIn("tokens", self.source)

    def test_structure_mode_takes_precedence_over_preview(self):
        result = self.request(include_input_output=False, input_output_preview=True)
        node = result["traces"][0]["flow"][0]
        self.assertFalse(set(node["attributes"]) & set(CONTENT_FIELDS))
        self.assertNotIn("input", node)
        self.assertNotIn("output", node)

    def test_latest_user_and_model_text_are_selected_after_normalization(self):
        self.source["attributes"]["gen_ai.input.messages"] = json.dumps(
            [
                {"role": "user", "parts": [{"type": "text", "content": "old" * 100_000}]},
                {"role": "user", "parts": [{"type": "text", "content": "最新🦋" * 300}]},
                {"role": "assistant", "parts": [{"type": "text", "content": "later assistant"}]},
            ],
            ensure_ascii=False,
        )
        self.source["attributes"]["gen_ai.output.messages"] = [
            {"role": "assistant", "parts": [{"type": "text", "content": "old"}]},
            {
                "role": "assistant",
                "parts": [
                    {"type": "text", "content": "answer" * 100},
                    {"type": "thinking", "thinking": "thought"},
                    {"type": "tool_call", "name": "lookup", "arguments": {}},
                ],
            },
        ]
        node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
        self.assertEqual(node["input"], ("最新🦋" * 300)[:255])
        self.assertEqual(node["output"], ("answer" * 100)[:255])
        self.assertFalse(set(node["attributes"]) & set(CONTENT_FIELDS))

    def test_tool_dictionary_and_first_list_item_keep_kv_shape(self):
        self.source["attributes"].update(
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.call.arguments": [{"path": "a" * 1000, "limit": 20}, {"ignored": "second"}],
                "gen_ai.tool.call.result": [[{"ok": True, "data": "b" * 1000}]],
            }
        )
        node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
        self.assertEqual(node["input"], {"path": "a" * 255, "limit": "20"})
        self.assertEqual(node["output"], {"ok": "true", "data": "b" * 255})

    def test_input_priority_and_output_fallbacks(self):
        attrs = self.source["attributes"]
        attrs["gen_ai.system_instructions"] = [{"type": "text", "content": "system"}]
        for role, part, expected in [
            ("assistant", {"type": "text", "content": "model"}, "model"),
            ("tool", {"type": "tool_call_response", "response": "result"}, "result"),
        ]:
            attrs["gen_ai.input.messages"] = [{"role": role, "parts": [part]}]
            self.assertEqual(self.request(input_output_preview=True)["traces"][0]["flow"][0]["input"], expected)
        attrs["gen_ai.input.messages"] = []
        self.assertEqual(self.request(input_output_preview=True)["traces"][0]["flow"][0]["input"], "system")
        attrs.pop("gen_ai.system_instructions")
        attrs["gen_ai.tool.definitions"] = [{"name": "not a prompt"}]
        self.assertEqual(self.request(input_output_preview=True)["traces"][0]["flow"][0]["input"], "")
        attrs["gen_ai.output.messages"] = [
            {
                "role": "assistant",
                "parts": [
                    {"type": "reasoning", "content": "reason"},
                    {"type": "tool_call", "name": "lookup", "arguments": {}},
                ],
            }
        ]
        self.assertEqual(self.request(input_output_preview=True)["traces"][0]["flow"][0]["output"], "reason")

    def test_model_preview_keeps_latest_tool_batch_without_changing_trace_summary(self):
        messages = [
            {"role": "user", "parts": [{"type": "text", "content": "继续"}]},
            {
                "role": "assistant",
                "parts": [
                    {"type": "tool_call", "id": "first", "name": "functions.exec", "arguments": {"cmd": "first"}},
                    {"type": "tool_call", "id": "second", "name": "lookup", "arguments": {"cmd": "second"}},
                ],
            },
            {
                "role": "tool",
                "parts": [{"type": "tool_call_response", "id": "first", "response": {"text": "a" * 1000}}],
            },
            {"role": "tool", "parts": [{"type": "tool_call_response", "id": "second", "response": {"text": "second"}}]},
        ]
        self.source["attributes"]["gen_ai.input.messages"] = messages
        full = self.request()["traces"][0]
        result = self.request(input_output_preview=True)["traces"][0]
        node = result["flow"][0]
        self.assertEqual(
            node["input_preview"],
            {
                "source": "tool",
                "tools": [
                    {"tool_name": "functions.exec", "value": '{"text":"' + "a" * 246 + "…"},
                    {"tool_name": "lookup", "value": '{"text":"second"}'},
                ],
            },
        )
        self.assertEqual(node["input"], "继续")
        self.assertEqual(result["input"], full["input"])
        self.assertEqual(result["output"], full["output"])
        self.assertNotIn("input_preview", full["flow"][0])
        self.assertEqual(self.source["attributes"]["gen_ai.input.messages"], messages)

    def test_new_user_message_replaces_tool_context_and_ignores_empty_trailing_messages(self):
        self.source["attributes"]["gen_ai.input.messages"].extend(
            [
                {"role": "tool", "parts": [{"type": "tool_call_response", "response": "old tool result"}]},
                {"role": "user", "parts": [{"type": "text", "content": "新的要求"}]},
                {"role": "assistant", "parts": [{"type": "text", "content": "  "}]},
            ]
        )
        node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
        self.assertEqual(node["input_preview"], {"source": "user", "value": "新的要求"})

    def test_model_tool_result_json_uses_compact_text_and_arrays_remain_one_tool(self):
        result = {"text": "a\nb", "count": 2}
        for response, expected in (
            (result, '{"text":"a\\nb","count":2}'),
            (json.dumps(result), '{"text":"a\\nb","count":2}'),
            (json.dumps([result, {"other": "second"}]), '[{"text":"a\\nb","count":2},{"other":"second"}]'),
            ([result], '[{"text":"a\\nb","count":2}]'),
        ):
            with self.subTest(response=response):
                self.source["attributes"]["gen_ai.input.messages"] = [
                    {
                        "role": "tool",
                        "name": "functions.exec",
                        "parts": [{"type": "tool_call_response", "response": response}],
                    }
                ]
                node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
                self.assertEqual(
                    node["input_preview"],
                    {"source": "tool", "tools": [{"tool_name": "functions.exec", "value": expected}]},
                )

    def test_model_tool_plain_text_does_not_gain_an_artificial_value_key(self):
        for response in ("plain text", '{"invalid":', "123"):
            with self.subTest(response=response):
                self.source["attributes"]["gen_ai.input.messages"] = [
                    {"role": "tool", "parts": [{"type": "tool_call_response", "response": response}]}
                ]
                node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
                self.assertEqual(
                    node["input_preview"], {"source": "tool", "tools": [{"tool_name": "", "value": response}]}
                )

    def test_non_tool_json_text_keeps_its_original_representation(self):
        content = '{"literal":"text"}'
        for role in ("user", "assistant"):
            with self.subTest(role=role):
                self.source["attributes"]["gen_ai.input.messages"] = [
                    {"role": role, "parts": [{"type": "text", "content": content}]}
                ]
                node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
                self.assertEqual(node["input_preview"], {"source": role, "value": content})

    def test_model_tool_output_preserves_all_calls_as_bounded_json(self):
        self.source["attributes"]["gen_ai.output.messages"] = [
            {
                "role": "assistant",
                "parts": [
                    {"type": "text", "content": "开始调用"},
                    {"type": "tool_call", "name": "functions.exec", "arguments": {"value": "x" * 1000, "count": 2}},
                    {"type": "tool_call", "name": "second", "arguments": {"ignored": True}},
                ],
            }
        ]
        node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
        self.assertEqual(
            node["output_preview"],
            {
                "source": "tool",
                "tools": [
                    {"tool_name": "functions.exec", "value": '{"value":"' + "x" * 245 + "…"},
                    {"tool_name": "second", "value": '{"ignored":true}'},
                ],
            },
        )

    def test_tool_result_without_matching_call_keeps_name_unknown_and_preserves_array(self):
        self.source["attributes"]["gen_ai.input.messages"].append(
            {
                "role": "tool",
                "parts": [
                    {"type": "tool_call_response", "id": "missing", "response": [{"text": "first"}, {"text": "second"}]}
                ],
            }
        )
        node = self.request(input_output_preview=True)["traces"][0]["flow"][0]
        self.assertEqual(
            node["input_preview"],
            {
                "source": "tool",
                "tools": [{"tool_name": "", "value": '[{"text":"first"},{"text":"second"}]'}],
            },
        )

    def test_agent_preview_and_summary_keep_existing_selection(self):
        self.source["attributes"]["gen_ai.operation.name"] = "invoke_agent"
        self.source["attributes"]["gen_ai.input.messages"].append(
            {"role": "tool", "parts": [{"type": "tool_call_response", "response": {"text": "tool result"}}]}
        )
        result = self.request(input_output_preview=True)["traces"][0]
        node = result["flow"][0]
        self.assertEqual(node["input"], "问题")
        self.assertEqual(result["input"], "问题")
        self.assertNotIn("input_preview", node)
        self.assertNotIn("output_preview", node)

    def test_model_preview_stops_at_the_latest_batch_and_keeps_repeated_tool_names(self):
        from apm_web.llm.builders.preview import model_message_preview

        messages = [
            {"role": "tool", "name": "old", "parts": [{"type": "tool_call_response", "response": "old"}]},
            {
                "role": "assistant",
                "parts": [
                    {"type": "tool_call", "id": "one", "name": "exec", "arguments": {}},
                    {"type": "tool_call", "id": "two", "name": "exec", "arguments": {}},
                ],
            },
            {
                "role": "tool",
                "parts": [
                    {"type": "tool_call_response", "id": "two", "response": "second completed first"},
                    {"type": "tool_result", "id": "one", "result": "first completed second"},
                ],
            },
            {"role": "assistant", "parts": [{"type": "text", "content": " "}]},
        ]
        self.assertEqual(
            model_message_preview(messages),
            {
                "source": "tool",
                "tools": [
                    {"tool_name": "exec", "value": "second completed first"},
                    {"tool_name": "exec", "value": "first completed second"},
                ],
            },
        )
        messages.append({"role": "assistant", "parts": [{"type": "text", "content": "done"}]})
        self.assertEqual(model_message_preview(messages), {"source": "assistant", "value": "done"})

    def test_model_preview_does_not_merge_tools_across_intervening_text(self):
        from apm_web.llm.builders.preview import model_message_preview

        self.assertEqual(
            model_message_preview(
                [
                    {
                        "role": "assistant",
                        "parts": [
                            {"type": "tool_call", "name": "old", "arguments": {}},
                            {"type": "text", "content": "new batch"},
                            {"type": "tool_call", "name": "latest", "arguments": {"count": 2}},
                        ],
                    }
                ]
            ),
            {"source": "tool", "tools": [{"tool_name": "latest", "value": '{"count":2}'}]},
        )
        self.assertEqual(
            model_message_preview(
                [
                    {"role": "tool", "name": "old", "parts": [{"type": "tool_result", "result": "old"}]},
                    {
                        "role": "tool",
                        "parts": [
                            {"type": "text", "content": "new batch"},
                            {"type": "tool_result", "name": "latest", "result": {"count": 2}},
                        ],
                    },
                ]
            ),
            {"source": "tool", "tools": [{"tool_name": "latest", "value": '{"count":2}'}]},
        )

    def test_all_products_project_metadata_without_indexed_messages(self):
        from constants.apm import LLMProduct

        for product in LLMProduct:
            with self.subTest(product=product):
                self.topology.get_system.return_value = {"is_support_llm": True, "product": product.value}
                self.query.query_by_group_ids.reset_mock()
                self.request(include_input_output=False)
                self.query.query_by_group_ids.assert_called_once()
                fields = self.query.query_by_group_ids.call_args.kwargs["fields"]
                self.assertTrue(fields)
                self.assertNotIn("attributes", fields)
                self.assertNotIn("attributes.gen_ai.input.messages", fields)
                self.assertNotIn("attributes.gen_ai.prompts.0.content", fields)

    def test_indexed_messages_use_adapter_and_raw_content_is_released(self):
        from apm_web.llm.builders.preview import prepare_flow_spans

        self.topology.get_system.return_value = {"is_support_llm": True, "product": "agentlens"}
        self.source["attributes"] = {
            "gen_ai.span.kind": "LLM",
            "gen_ai.usage.input_tokens": 37,
            "gen_ai.prompts.0.role": "user",
            "gen_ai.prompts.0.content": "old",
            "gen_ai.prompts.1.role": "user",
            "gen_ai.prompts.1.content": "new",
        }
        sources = [self.source.copy()]
        spans = prepare_flow_spans(sources, self.topology, include_input_output=True, preview=True)
        self.assertEqual(spans[0]["input"], "new")
        self.assertEqual(spans[0]["attributes"]["gen_ai.usage.input_tokens"], 37)
        self.assertFalse(set(spans[0]["attributes"]) & set(CONTENT_FIELDS))
        self.assertNotIn("attributes", sources[0])

    def test_product_projection_preserves_type_and_token_aliases(self):
        from apm_web.llm.adapter import adapt_spans
        from apm_web.llm.adapter.fields import flow_query_fields
        from apm_web.llm.builders.preview import prepare_flow_spans
        from constants.apm import LLMProduct

        products = {
            LLMProduct.DEFAULT.value: {
                "gen_ai.operation.name": "chat",
                "gen_ai.usage.input_tokens": 10,
            },
            LLMProduct.AGENTLENS.value: {
                "gen_ai.span.kind": "LLM",
                "gen_ai.usage.input_tokens": 10,
                "gen_ai.prompts.0.role": "user",
                "gen_ai.prompts.0.content": "question",
            },
            LLMProduct.AIDEV.value: {
                "llm.request.type": "chat",
                "gen_ai.usage.prompt_tokens": 10,
                "gen_ai.usage.completion_tokens": 3,
                "gen_ai.usage.cache_creation_input_tokens": 5,
                "llm.input": "question",
            },
            LLMProduct.GALILEO.value: {
                "gen_ai.operation.name": "chat",
                "gen_ai.usage.input_tokens": 10,
                "gen_ai.usage.cache_creation.input_tokens": 5,
            },
            LLMProduct.LANGFUSE.value: {
                "langfuse.observation.type": "generation",
                "langfuse.observation.usage_details": '{"input":10,"output":3}',
                "langfuse.observation.input": "question",
            },
        }
        for product, attributes in products.items():
            with self.subTest(product=product):
                self.topology.get_system.return_value = {"is_support_llm": True, "product": product}
                source = {**self.source, "attributes": attributes, "events": []}
                expected = adapt_spans([source], self.topology)[0]
                fields = flow_query_fields(False, products=(product,))
                projected = {
                    **source,
                    "attributes": {key: value for key, value in attributes.items() if f"attributes.{key}" in fields},
                }
                result = prepare_flow_spans([projected], self.topology, include_input_output=False, preview=True)[0]
                self.assertEqual(result["span_type"], expected["span_type"])
                for key, value in expected["attributes"].items():
                    if key.startswith("gen_ai.usage."):
                        self.assertEqual(result["attributes"][key], value)

    def test_indexed_preview_projection_keeps_messages_and_omits_unrelated_attributes(self):
        from fnmatch import fnmatchcase

        from apm_web.llm.adapter.fields import flow_query_fields
        from apm_web.llm.builders.preview import prepare_flow_spans

        self.topology.get_system.return_value = {"is_support_llm": True, "product": "agentlens"}
        source = {
            **self.source,
            "attributes": {
                "gen_ai.span.kind": "LLM",
                "gen_ai.usage.input_tokens": 37,
                "gen_ai.prompts.0.role": "user",
                "gen_ai.prompts.0.content": "old",
                "gen_ai.prompts.1.role": "user",
                "gen_ai.prompts.1.content": "new",
                "gen_ai.completion.0.role": "assistant",
                "gen_ai.completion.0.content": "answer",
                "large.unrelated": "x" * 100_000,
            },
        }
        fields = flow_query_fields(True, True, products=("agentlens",))
        self.assertNotIn("attributes", fields)
        self.assertNotIn("events", fields)
        projected = {
            **source,
            "attributes": {
                key: value
                for key, value in source["attributes"].items()
                if any(fnmatchcase(f"attributes.{key}", field) for field in fields)
            },
        }
        self.assertNotIn("large.unrelated", projected["attributes"])
        span = prepare_flow_spans([projected], self.topology, include_input_output=True, preview=True)[0]
        self.assertEqual((span["input"], span["output"]), ("new", "answer"))

    def test_each_parsed_message_list_is_released_before_next_span_is_adapted(self):
        import weakref

        from apm_web.llm.adapter import adapt_spans
        from apm_web.llm.builders.preview import prepare_flow_spans

        class Messages(list):
            pass

        sources = [
            {
                **self.source,
                "span_id": str(index),
                "attributes": {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.input.messages": Messages(
                        [{"role": "user", "parts": [{"type": "text", "content": "x" * 100_000}]}]
                    ),
                },
            }
            for index in range(2)
        ]
        first_messages = weakref.ref(sources[0]["attributes"]["gen_ai.input.messages"])
        calls = 0

        def adapt(raw, topology, main_call):
            nonlocal calls
            if calls:
                self.assertIsNone(first_messages())
            calls += 1
            return adapt_spans(raw, topology, main_call)

        with mock.patch("apm_web.llm.builders.preview.adapt_spans", new=adapt):
            spans = prepare_flow_spans(sources, self.topology, include_input_output=True, preview=True)
        self.assertIsNone(first_messages())
        self.assertEqual(len(spans), 2)
        self.assertEqual(len(spans[0]["input"]), 255)
