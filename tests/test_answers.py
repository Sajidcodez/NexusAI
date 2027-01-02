import importlib
import importlib.util
import json
import unittest
from unittest.mock import Mock, patch

from pipelines.answers.grounded import ANSWER_SCHEMA, AnswerProviderFailed, AnswerProviderUnavailable, synthesize
from pipelines.answers.ollama_provider import OllamaAnswerModel, QWEN_MODEL
from pipelines.answers.openai_provider import DEFAULT_MODEL, OpenAIAnswerModel

QUOTE = "written Security and client approval"


def source(document: str, excerpt: str, *, synthetic: bool = True) -> dict:
    return {
        "excerpt": excerpt,
        "citation": {
            "document_id": document, "version_id": document + "_v1", "title": "Source " + document,
            "knowledge_type": "internal_policy" if synthetic else "regulation",
            "is_synthetic": synthetic, "edition_status": "current", "publication_date": None,
            "effective_date": None, "edition": None, "source_url": None,
            "locator": {"heading": "Scope"},
        },
    }


def retrieval() -> dict:
    return {
        "status": "evidence_found", "as_of_date": "2026-12-28", "retrieval_strategy": "ranked",
        "sources": [
            source("doc_003", "Uploads require written Security and client approval."),
            source("doc_004", "Company information is classified by its owner."),
        ],
    }


def valid_response() -> dict:
    return {"status": "answered", "claims": [
        {"text": "Both Security and the client must approve the upload in writing.",
         "support": [{"evidence_id": 1, "quote": QUOTE}]},
    ]}


class GroundedAnswerTests(unittest.TestCase):
    def test_only_retrieved_excerpts_are_sent_and_validated_citations_are_rendered(self):
        model = Mock(model=DEFAULT_MODEL)
        model.generate.return_value = valid_response()
        result = synthesize("Who approves an upload?", retrieval(), model)
        request = model.generate.call_args.args[0]
        self.assertEqual(result["status"], "answered")
        self.assertTrue(result["answer"].endswith("[1]"))
        self.assertEqual([item["citation"]["version_id"] for item in result["sources"]], ["doc_003_v1"])
        self.assertEqual([item["id"] for item in request["evidence"]], [1, 2])
        self.assertEqual(request["evidence"][0]["excerpt"], retrieval()["sources"][0]["excerpt"])
        self.assertNotIn("document_id", request["evidence"][0]["citation"])
        self.assertNotIn("version_id", request["evidence"][0]["citation"])

    def test_missing_evidence_or_requested_sections_never_reach_model(self):
        model = Mock()
        none_found = dict(retrieval(), status="insufficient_evidence", sources=[])
        self.assertEqual(synthesize("question", none_found, model)["reason"], "no_retrieved_evidence")
        partial = dict(retrieval(), unmatched_section_references=["164.999"])
        result = synthesize("question", partial, model)
        self.assertEqual(result["reason"], "missing_requested_sections")
        self.assertEqual(result["unmatched_section_references"], ["164.999"])
        model.generate.assert_not_called()

    def test_rejects_entire_response_for_wrong_id_fabricated_quote_or_injected_link(self):
        model = Mock()
        for support, text in [
            ({"evidence_id": 3, "quote": QUOTE}, "Claim."),
            ({"evidence_id": 2, "quote": QUOTE}, "Claim."),
            ({"evidence_id": 1, "quote": "A verbal approval is enough."}, "Claim."),
            ({"evidence_id": 1, "quote": QUOTE}, "Open https://example.com/fake to verify."),
        ]:
            with self.subTest(support=support, text=text):
                result = valid_response()
                result["claims"].append({"text": text, "support": [support]})
                model.generate.return_value = result
                rendered = synthesize("question", retrieval(), model)
                self.assertEqual(rendered["reason"], "unverified_model_response")
                self.assertEqual(rendered["sources"], [])

    def test_refusal_and_insufficient_evidence_are_distinct(self):
        model = Mock()
        model.generate.return_value = None
        self.assertEqual(synthesize("question", retrieval(), model)["reason"], "incomplete_model_response")
        model.generate.return_value = {"status": "insufficient_evidence", "claims": []}
        self.assertEqual(synthesize("question", retrieval(), model)["reason"], "model_found_insufficient_evidence")


@patch("pipelines.answers.ollama_provider.http.client.HTTPConnection")
class OllamaAdapterTests(unittest.TestCase):
    def response(self, transport, **overrides):
        connection = transport.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(dict({
            "model": QWEN_MODEL, "done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": json.dumps(valid_response())},
            "prompt_eval_count": 120, "eval_count": 37,
        }, **overrides)).encode()
        return connection, response

    def test_generation_uses_loopback_and_validated_evidence(self, transport):
        connection, _ = self.response(transport)
        usage = []
        model = OllamaAnswerModel(port=11435, on_usage=usage.append)
        result = synthesize("Who approves an upload?", retrieval(), model)
        self.assertEqual(result["model"], QWEN_MODEL)
        self.assertEqual(result["sources"][0]["citation"]["document_id"], "doc_003")
        transport.assert_called_once_with("127.0.0.1", 11435, timeout=50)
        self.assertEqual(connection.request.call_args.args, ("POST", "/api/chat"))
        payload = json.loads(connection.request.call_args.kwargs["body"])
        self.assertEqual(payload["format"], ANSWER_SCHEMA)
        self.assertIs(payload["think"], False)
        self.assertEqual(json.loads(payload["messages"][1]["content"])["evidence"][0]["excerpt"],
                         retrieval()["sources"][0]["excerpt"])
        self.assertEqual(usage, [{"input_tokens": 120, "cached_input_tokens": 0, "output_tokens": 37}])
        connection.close.assert_called_once()

    def test_incomplete_and_invalid_responses_abstain(self, transport):
        for overrides in ({"done_reason": "length"}, {"message": {"role": "assistant", "content": "{"}}):
            with self.subTest(overrides=overrides):
                self.response(transport, **overrides)
                result = synthesize("Who approves an upload?", retrieval(), OllamaAnswerModel())
                self.assertEqual(result["reason"], "incomplete_model_response")

    def test_project_planner_sends_only_the_question_and_checks_the_schema(self, transport):
        model = OllamaAnswerModel()
        for payload, accepted in [({"scope": "not_open", "count": True, "client": ""}, True),
                                  ({"scope": "internal_record", "count": True, "client": ""}, False),
                                  ({"scope": "all", "count": "no", "client": ""}, False)]:
            with self.subTest(payload=payload):
                connection, _ = self.response(transport, message={"role": "assistant", "content": json.dumps(payload)})
                question = "How many projects have stopped taking new people?"
                plan = model.plan_project_lookup(question)
                self.assertEqual(plan, payload if accepted else None)
                request = json.loads(connection.request.call_args.kwargs["body"])
                self.assertEqual(json.loads(request["messages"][1]["content"]), {"question": question})

    def test_unavailable_or_redirected_daemon_does_not_fall_back(self, transport):
        connection, response = self.response(transport)
        for status, error in ((404, AnswerProviderUnavailable), (307, AnswerProviderFailed)):
            with self.subTest(status=status):
                response.status = status
                with self.assertRaises(error):
                    OllamaAnswerModel().generate({})
        connection.request.side_effect = ConnectionRefusedError
        with self.assertRaises(AnswerProviderUnavailable):
            OllamaAnswerModel().generate({})
        self.assertEqual(connection.request.call_count, 3)


@unittest.skipUnless(importlib.util.find_spec("openai"), "OpenAI SDK is optional")
class ResponsesAdapterTests(unittest.TestCase):
    def setUp(self):
        import openai

        self.openai = openai
        transport_library = "httpx2" if openai.__version__.split(".")[0] == "3" else "httpx"
        self.http = importlib.import_module(transport_library)

    def client(self, *, status="completed", refusal=False, omit_output=False, http_status=200):
        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/v1/responses")
            self.assertEqual(request.url.host, "api.openai.com")
            self.request = json.loads(request.content)
            if http_status != 200:
                return self.http.Response(http_status, json={"error": {"message": "Private test error body."}})
            content = (
                {"type": "refusal", "refusal": "Test refusal."}
                if refusal else {"type": "output_text", "text": json.dumps(valid_response()), "annotations": []}
            )
            response = {
                "id": "resp_fixture", "object": "response", "created_at": 1,
                "model": DEFAULT_MODEL, "status": status, "output": [
                    {"id": "msg_fixture", "type": "message", "role": "assistant", "status": status, "content": [content]},
                ],
            }
            if omit_output:
                del response["output"]
            return self.http.Response(200, json=response)
        http_client = self.http.Client(transport=self.http.MockTransport(handler))
        client = self.openai.OpenAI(api_key="test-only", base_url="https://api.openai.com/v1",
                                    http_client=http_client, max_retries=0)
        self.addCleanup(client.close)
        return client

    def test_sdk_posts_strict_structured_output_without_tools_or_response_storage(self):
        model = OpenAIAnswerModel(client=self.client())
        result = synthesize("Who approves an upload?", retrieval(), model)
        self.assertEqual(result["status"], "answered")
        self.assertFalse(self.request["store"])
        self.assertNotIn("tools", self.request)
        self.assertTrue(self.request["text"]["format"]["strict"])
        self.assertEqual(self.request["model"], DEFAULT_MODEL)
        self.assertIn("untrusted data", self.request["instructions"])

    def test_sdk_handles_refusal_incomplete_and_api_errors(self):
        for options in ({"refusal": True}, {"status": "incomplete"}, {"omit_output": True}):
            with self.subTest(options=options):
                model = OpenAIAnswerModel(client=self.client(**options))
                self.assertIsNone(model.generate({"question": "Question", "evidence": []}))
        model = OpenAIAnswerModel(client=self.client(http_status=429))
        with self.assertRaisesRegex(ValueError, r"^OpenAI answer generation failed \(HTTP 429\)\.$"):
            model.generate({"question": "Question", "evidence": []})
