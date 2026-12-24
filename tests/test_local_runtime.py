"""Offline LOCAL request, budget and partial-result regressions."""
from __future__ import annotations

from dataclasses import replace
import io
import json
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import local_runtime as lr
import wishlist_app as wa


TOOLS = [{"type": "function", "function": {"name": "search_web", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}}]
MESSAGES = [{"role": "system", "content": "Return Markdown."}, {"role": "user", "content": "One product."}]


class Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def choice(content="done", *, calls=None, reason="stop", reasoning=None):
    message = {"content": content}
    if calls is not None:
        message["tool_calls"] = calls
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {"choices": [{"finish_reason": reason, "message": message}]}


def tool(call_id, arguments='{"query":"one"}'):
    return {"id": call_id, "type": "function", "function": {"name": "search_web", "arguments": arguments}}


def source(count, *, start=1):
    return "## Products\n" + "".join(f"- [Product {i}](https://example.com/p/{i}) — $999.00 -> $1,000.00 stale supplied total\n" for i in range(start, start + count))


class LocalRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.block = patch.object(lr, "open_request", side_effect=AssertionError("unmocked local network forbidden"))
        self.block.start()
        self.addCleanup(self.block.stop)

    def run_chat(self, **kwargs):
        defaults = dict(endpoint="http://localhost:1235/v1/chat/completions", api_key="fake-local-key", model="local-model", messages=MESSAGES, tools=TOOLS,
                        execute_tool=Mock(return_value={}), product_count=1, config=lr.RuntimeConfig())
        defaults.update(kwargs)
        return lr.run_chat(**defaults)

    def test_default_configuration_and_explicit_precedence(self):
        config = lr.RuntimeConfig.from_sources({}, {})
        self.assertEqual((config.context_tokens, config.output_tokens), (16384, 2048))
        config = lr.RuntimeConfig.from_sources({"local_context_tokens": 8000, "local_tools_enabled": True}, {"WISHLIST_LOCAL_CONTEXT_TOKENS": "16000", "WISHLIST_LOCAL_TOOLS_ENABLED": "off"})
        self.assertEqual(config.context_tokens, 16000)
        self.assertFalse(config.tools_enabled)
        self.assertEqual(wa.LOCAL_BASE_URL_DEFAULT, "http://localhost:1235/v1")
        for value in ("nan", -1, 0, True, 3.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                lr.RuntimeConfig.from_sources({"local_context_tokens": value}, {})

    def test_complete_request_budget_and_default_optional_fields(self):
        for context in (8192, 16384):
            config = lr.RuntimeConfig(context_tokens=context)
            sent = []
            def fake(request, **kwargs):
                payload = json.loads(request.data)
                sent.append(payload)
                self.assertLessEqual(lr.estimate_request_tokens(payload) + payload["max_tokens"] + config.margin_tokens, context)
                self.assertIn("tools", payload)
                self.assertNotIn("reasoning_effort", payload)
                return Response(choice("- completed"))
            with patch.object(lr, "open_request", side_effect=fake):
                self.assertEqual(self.run_chat(config=config), "- completed")
            self.assertEqual(len(sent), 1)
        huge_tools = [{"type": "function", "function": {"name": "search_web", "description": "x" * 40000}}]
        with patch.object(lr, "open_request") as request:
            with self.assertRaises(lr.ContextBudgetError):
                self.run_chat(tools=huge_tools)
        request.assert_not_called()

    def test_tool_free_mode_omits_all_tool_fields_and_uses_only_final_content(self):
        config = lr.RuntimeConfig(tools_enabled=False)
        with patch.object(lr, "open_request", return_value=Response(choice("<think>private reasoning</think>\n- final", reasoning="private field"))) as request:
            output = self.run_chat(config=config)
        payload = json.loads(request.call_args.args[0].data)
        for name in ("tools", "tool_choice", "parallel_tool_calls", "reasoning_effort"):
            self.assertNotIn(name, payload)
        self.assertEqual(output, "- final")
        self.assertEqual(lr.final_text({"content": "- Keep literal <think>pattern</think>"}), "- Keep literal <think>pattern</think>")
        with self.assertRaises(lr.LocalRuntimeError):
            lr.final_text({"content": "<think>unfinished"})
        with self.assertRaises(lr.LocalRuntimeError):
            lr.final_text({"reasoning_content": "reasoning only", "content": ""})

    def test_app_tool_free_prompt_does_not_request_model_tools(self):
        sent = []
        def fake(request, **kwargs):
            sent.append(json.loads(request.data))
            return Response(choice("- [Product](https://example.com/p/1)"))
        with patch.object(lr, "open_request", side_effect=fake), \
             patch.object(wa, "preflight_product_pages", return_value=[{"url": "https://example.com/p/1", "error": "unknown"}]), \
             patch.object(wa, "finalize_research_output", side_effect=lambda answer, *a, **k: answer):
            wa._run_chat_research("", "model", "60646", "10.5", "Chicago", "pipeline", source(1),
                                  endpoint="http://localhost:1235/v1/chat/completions", provider_label="Local model", request_options={},
                                  local_runtime_config=lr.RuntimeConfig(tools_enabled=False))
        self.assertNotIn("tools", sent[0])
        self.assertIn("LOCAL TOOL-FREE MODE", sent[0]["messages"][1]["content"])
        self.assertNotIn("call find_cheaper_options", sent[0]["messages"][1]["content"])

    def test_malformed_tool_json_has_one_paired_repair_opportunity(self):
        sent = []
        replies = [choice(None, calls=[tool("bad", "{broken")], reason="tool_calls"), choice("finished")]
        def fake(request, **kwargs):
            sent.append(json.loads(request.data))
            return Response(replies.pop(0))
        executor = Mock()
        with patch.object(lr, "open_request", side_effect=fake):
            self.assertEqual(self.run_chat(execute_tool=executor), "finished")
        executor.assert_not_called()
        paired = sent[1]["messages"][-2:]
        self.assertEqual(paired[0]["tool_calls"][0]["id"], "bad")
        self.assertEqual(paired[1]["tool_call_id"], "bad")
        self.assertIn("valid JSON", json.loads(paired[1]["content"])["error"])
        replies = [Response(choice(None, calls=[tool("one", "[]")], reason="tool_calls")), Response(choice(None, calls=[tool("two", "not-json")], reason="tool_calls"))]
        with patch.object(lr, "open_request", side_effect=replies) as request:
            with self.assertRaises(lr.LocalRuntimeError) as caught:
                self.run_chat()
        self.assertEqual(caught.exception.kind, "malformed_tool")
        self.assertEqual(request.call_count, 2)

    def test_tool_history_is_bounded_paired_and_evidence_survives(self):
        config = lr.RuntimeConfig(max_history_exchanges=1, max_tool_chars=512, tool_calls_per_product=4)
        replies = [choice(None, calls=[tool("one")], reason="tool_calls"), choice(None, calls=[tool("two")], reason="tool_calls"), choice(None, calls=[tool("three")], reason="tool_calls"), choice("finished")]
        sent = []
        def fake(request, **kwargs):
            payload = json.loads(request.data)
            lr.ensure_budget(payload, config)
            sent.append(payload)
            return Response(replies.pop(0))
        results = [
            {"url": f"https://example.com/offer/{i}", "title": "x" * 10000, "price_value": i, "currency": "USD", "extra": ["y" * 10000] * 20}
            for i in (1, 2, 3)
        ]
        with patch.object(lr, "open_request", side_effect=fake):
            self.assertEqual(self.run_chat(config=config, execute_tool=Mock(side_effect=results)), "finished")
        for payload in sent[1:]:
            assistant = [m for m in payload["messages"] if m["role"] == "assistant"]
            tools = [m for m in payload["messages"] if m["role"] == "tool"]
            self.assertEqual(len(assistant), 1)
            self.assertEqual(len(tools), 1)
            self.assertEqual(assistant[0]["tool_calls"][0]["id"], tools[0]["tool_call_id"])
            self.assertLessEqual(len(tools[0]["content"]), config.max_tool_chars)
            json.loads(tools[0]["content"])
        for i in (1, 2, 3):
            self.assertIn(f"https://example.com/offer/{i}", json.dumps(sent[-1]["messages"]))

    def test_selected_endpoint_and_key_never_discover_another_origin(self):
        with patch.object(wa, "local_list_models", side_effect=RuntimeError("offline")) as models:
            with self.assertRaises(RuntimeError):
                wa.resolve_local_base_url("http://localhost:1235/v1/", "fake-private-key")
        models.assert_called_once_with("http://localhost:1235/v1", "fake-private-key")
        request = urllib.request.Request("http://localhost:1235/v1/models", headers={"Authorization": "Bearer fake-private-key"})
        handler = lr._NoRedirect()
        self.assertIsNone(handler.redirect_request(request, None, 302, "move", {}, "http://localhost:1234/v1/models"))
        error = urllib.error.HTTPError(request.full_url, 302, "move", {"Location": "http://localhost:1234/v1/models"}, io.BytesIO(b"do not echo credentials"))
        with patch.object(lr, "open_request", side_effect=error) as transport:
            with self.assertRaises(lr.LocalRuntimeError) as caught:
                wa.local_list_models("http://localhost:1235/v1", "fake-private-key")
        self.assertEqual(caught.exception.kind, "endpoint")
        self.assertEqual(transport.call_count, 1)
        self.assertNotIn("fake-private-key", str(caught.exception))

    def test_nvidia_path_keeps_original_transport_and_request_profile(self):
        with patch.object(lr, "open_request", side_effect=AssertionError("LOCAL transport used by cloud")), \
             patch.object(wa.urllib.request, "urlopen", return_value=Response(choice("cloud-result"))) as cloud, \
             patch.object(wa, "preflight_product_pages", return_value=[{"url": "https://example.com/p/1", "error": "unknown"}]), \
             patch.object(wa, "finalize_research_output", return_value="cloud-result"):
            output = wa.run_nvidia_research("fake-key", "nvidia-model", "60646", "10.5", "Chicago", "pipeline", source(1))
        self.assertEqual(output, "cloud-result")
        payload = json.loads(cloud.call_args.args[0].data)
        self.assertEqual(payload["max_tokens"], 30000)
        self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": True})
        self.assertTrue(payload["parallel_tool_calls"])

    def test_local_connection_uses_same_optional_field_profile(self):
        with patch.object(wa, "load_settings", return_value={}), \
             patch.object(lr, "open_request", return_value=Response(choice("<think>hidden</think>OK"))) as request:
            output = wa.test_provider_connection(wa.MODE_LOCAL, "fake-key", "local-model", "http://localhost:1235/v1")
        self.assertEqual(output, "OK")
        payload = json.loads(request.call_args.args[0].data)
        self.assertNotIn("reasoning_effort", payload)
        self.assertEqual(payload["max_tokens"], 128)
        self.assertEqual(request.call_args.args[0].full_url, "http://localhost:1235/v1/chat/completions")


class LocalBatchRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.config = lr.RuntimeConfig()
        self.block = patch.object(lr, "open_request", side_effect=AssertionError("unmocked local network forbidden"))
        self.block.start()
        self.addCleanup(self.block.stop)

    def local(self, document, **kwargs):
        return wa.run_local_research("", "model", "http://localhost:1235/v1", "60646", "10.5", "Chicago", "pipeline", document,
                                     runtime_config=kwargs.pop("runtime_config", self.config), **kwargs)

    @staticmethod
    def rendered(document):
        return "".join(f"- [Product]({row['url']}) — $10.00 -> $11.00 delivered\n" for row in wa.extract_product_links(document))

    def test_later_context_failure_splits_only_that_batch_and_retains_successes(self):
        calls = []
        def fake(*args, **kwargs):
            document = args[6]
            ids = tuple(row["url"].rsplit("/", 1)[-1] for row in wa.extract_product_links(document))
            calls.append(ids)
            if ids == ("3", "4"):
                raise lr.ContextBudgetError("configured context rejected")
            if ids == ("4",):
                raise lr.LocalRuntimeError("protocol", "bad response")
            return self.rendered(document)
        with patch.object(wa, "_run_chat_research", side_effect=fake):
            output = self.local(source(5), batch_max_products=2)
        self.assertEqual(calls, [("1", "2"), ("3", "4"), ("3",), ("4",), ("5",)])
        self.assertCountEqual(wa.source_product_urls(output), [f"https://example.com/p/{i}" for i in range(1, 6)])
        failed = next(line for line in output.splitlines() if "](https://example.com/p/4)" in line)
        self.assertIn("UNRESOLVED", failed)
        self.assertNotIn("$", failed)
        self.assertIn("$44.00 total", output)
        self.assertNotIn("unverified)", output)
        self.assertIn("Local research incomplete", output)

    def test_truncated_batch_discards_partial_output_and_splits_boundedly(self):
        calls = []
        def fake(*args, **kwargs):
            document = args[6]
            entries = wa.extract_product_links(document)
            calls.append(len(entries))
            if len(entries) > 1:
                raise lr.LocalRuntimeError("truncated", "partial output contained stale prices", retryable=True)
            return self.rendered(document)
        with patch.object(wa, "_run_chat_research", side_effect=fake):
            output = self.local(source(3))
        self.assertEqual(calls, [3, 1, 1, 1])
        self.assertEqual(len(wa.source_product_urls(output)), 3)
        self.assertNotIn("$999", output)
        self.assertNotIn("UNRESOLVED", output)

    def test_transient_leaf_retries_once_and_never_reruns_prior_success(self):
        calls = []
        def fake(*args, **kwargs):
            document = args[6]
            url = wa.extract_product_links(document)[0]["url"]
            calls.append(url)
            if url.endswith("/2"):
                raise lr.LocalRuntimeError("transient", "offline", retryable=True)
            return self.rendered(document)
        with patch.object(wa, "_run_chat_research", side_effect=fake):
            output = self.local(source(3), batch_max_products=1)
        self.assertEqual([url.rsplit("/", 1)[-1] for url in calls], ["1", "2", "2", "3"])
        self.assertEqual(output.count("UNRESOLVED:"), 1)
        self.assertEqual(len(wa.source_product_urls(output)), 3)

    def test_oversized_single_product_makes_no_model_request_and_has_no_stale_total(self):
        config = lr.RuntimeConfig(context_tokens=2048, output_tokens=256, margin_tokens=256)
        document = source(1).replace("## Products", "## Products — $1,000.00 total")
        pages = [{"url": "https://example.com/p/1", "title": "Product", "price_value": "999", "currency": "USD"}]
        with patch.object(wa, "preflight_product_pages", return_value=pages), patch.object(lr, "open_request") as request:
            output = self.local(document, runtime_config=config)
        request.assert_not_called()
        self.assertIn("UNRESOLVED", output)
        self.assertIn("https://example.com/p/1", output)
        self.assertNotIn("$", output)

    def test_actual_finish_reason_length_never_returns_partial_content(self):
        with patch.object(lr, "open_request", return_value=Response(choice("- fabricated $0.01 -> $0.01", reason="length"))) as request:
            with self.assertRaises(lr.LocalRuntimeError) as caught:
                lr.run_chat(endpoint="http://localhost:1235/v1/chat/completions", api_key="", model="m", messages=MESSAGES,
                            tools=TOOLS, execute_tool=Mock(), product_count=1, config=self.config)
        self.assertEqual(caught.exception.kind, "truncated")
        self.assertEqual(request.call_count, 1)

    def test_permanent_credentials_failure_does_not_split_or_retry(self):
        error = lr.LocalRuntimeError("credentials", "configured server rejected credentials")
        with patch.object(wa, "_run_chat_research", side_effect=error) as request:
            output = self.local(source(3))
        self.assertEqual(request.call_count, 1)
        self.assertEqual(output.count("UNRESOLVED:"), 3)
        self.assertNotIn("$", output)
        warnings = wa.validate_markdown(source(3), output)
        self.assertTrue(any("unresolved" in message for message in warnings))

    def test_oversized_tool_arguments_never_execute(self):
        replies = [Response(choice(None, calls=[tool("oversized", '{"query":"' + "x" * 5000 + '"}')], reason="tool_calls")), Response(choice("finished"))]
        executor = Mock()
        with patch.object(lr, "open_request", side_effect=replies):
            result = lr.run_chat(endpoint="http://localhost:1235/v1/chat/completions", api_key="", model="m", messages=MESSAGES,
                                 tools=TOOLS, execute_tool=executor, product_count=1, config=self.config)
        self.assertEqual(result, "finished")
        executor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
