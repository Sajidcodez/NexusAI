"""HTTP contract and boundary tests using real Silver artifacts and a fake answer provider."""

import importlib.util
import json
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

if not importlib.util.find_spec("fastapi") or not importlib.util.find_spec("httpx"):
    raise unittest.SkipTest("Install the API and test extras to exercise the HTTP interface")

from fastapi.testclient import TestClient

from pipelines.answers.openai_provider import AnswerProviderFailed, AnswerProviderUnavailable, OpenAIAnswerModel
from pipelines.api.app import EMPLOYEE_HEADER, create_app
from pipelines.api.boundary import MAX_JSON_BYTES
from pipelines.ingestion.silver import Source, ingest
from pipelines.retrieval.search import SilverSearch
from pipelines.synthetic.company import generate_company, serialize
from pipelines.synthetic.documents import generate_documents


GENERAL = {"question": "What approvals are required to upload confidential client data to an external AI service?",
           "source_type": "internal_policy", "limit": 2}
CASE = {"question": "Aster Vale patient scheduling external AI extract written approval",
        "source_type": "internal_record"}
QUOTE = "written Security and client approval"
UNKNOWN_VERSION = "missing_version"


class NexusAITestFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        workspace = Path(temporary.name)
        neutral = workspace / "synthetic"
        neutral.mkdir()
        cls.company = generate_company()
        sources = []
        cls.versions = {}
        for metadata, body in generate_documents(cls.company):
            if metadata["document_id"] not in {"doc_002", "doc_003", "doc_006", "doc_019"}:
                continue
            edition = "historical" if metadata["status"] == "superseded" else "current"
            filename = metadata["version_id"] + ".md"
            (neutral / filename).write_text(body, encoding="utf-8")
            sources.append(Source(metadata["document_id"], metadata["version_id"], edition, "md", neutral,
                                  filename, metadata["content_sha256"], metadata))
            cls.versions[(metadata["document_id"], edition)] = metadata["version_id"]

        from hashlib import sha256

        public = workspace / "external"
        public.mkdir()
        rule = """<html><body><span class="CFRGRANULE">
        <span class="SECTION"><span class="SECTNO">§ 164.308</span>
        <span class="SUBJECT">Administrative safeguards.</span>
        <span class="P">The entity designates an official responsible for the security program.</span></span>
        <span class="SECTION"><span class="SECTNO">§ 164.312</span>
        <span class="SUBJECT">Technical safeguards.</span>
        <span class="P">The entity implements technical controls for access to protected records.</span></span>
        </span></body></html>""".encode()
        (public / "rule.html").write_bytes(rule)
        digest = sha256(rule).hexdigest()
        metadata = {
            "source_id": "us-hipaa-security-rule", "title": "45 CFR Test Fixture",
            "knowledge_type": "regulation", "is_synthetic": False, "publication_date": "2025-10-01",
            "edition": "Fixture edition", "source_url": "https://example.com/rule.html",
        }
        sources.append(Source("us-hipaa-security-rule", digest, "current", "html", public, "rule.html",
                              digest, metadata))
        cls.silver = workspace / "silver"
        company_path = workspace / "company.json"
        company_path.write_text(serialize(cls.company), encoding="utf-8")
        with patch("pipelines.ingestion.silver._bronze_sources", return_value=sources):
            ingest(workspace, company_path, cls.silver)
        cls.ordinary = "emp_007"
        cls.admin = next(e["employee_id"] for e in cls.company["employees"]
                         if set(e["role_ids"]) == {"role_admin", "role_employee"})
        cls.reviewer = next(e["employee_id"] for e in cls.company["employees"] if "role_compliance" in e["role_ids"])

    def client(self, model=None, silver=None):
        return TestClient(create_app(SilverSearch(silver or self.silver, self.company), model),
                          base_url="http://127.0.0.1")

    def headers(self, employee=None):
        return {EMPLOYEE_HEADER: employee or self.ordinary}

    def source_url(self, key, edition="current"):
        return f"/v1/sources/{key}/{self.versions[(key, edition)]}"


class APIContractTests(NexusAITestFixture):
    def test_health_and_openapi_paths(self):
        with self.client() as client:
            health = client.get("/health")
            self.assertEqual(health.json(), {"status": "ready"})
            self.assertEqual(health.headers["cache-control"], "no-store")
            schema = client.get("/openapi.json").json()["paths"]
            self.assertIn("post", schema["/v1/search"])
            self.assertIn("post", schema["/v1/answers"])
            self.assertIn("get", schema["/v1/sources/{document_id}/{version_id}"])
            self.assertEqual(client.get("/v1/search").status_code, 405)
            untrusted_host = client.get("/health", headers={"Host": "untrusted.example"})
            self.assertEqual(untrusted_host.status_code, 400)
            self.assertEqual(untrusted_host.headers["cache-control"], "no-store")

    def test_every_versioned_route_requires_one_known_identity(self):
        calls = [
            ("POST", "/v1/search", {"json": GENERAL}),
            ("POST", "/v1/answers", {"json": GENERAL}),
            ("GET", self.source_url("doc_003"), {}),
        ]
        with self.client() as client:
            for method, url, args in calls:
                for headers in (
                    {},
                    self.headers("emp_999"),
                    self.headers("role_admin"),
                    [(EMPLOYEE_HEADER, self.ordinary), (EMPLOYEE_HEADER, self.reviewer)],
                    [(EMPLOYEE_HEADER, self.ordinary), (EMPLOYEE_HEADER, self.ordinary)],
                ):
                    with self.subTest(url=url, headers=headers):
                        response = client.request(method, url, headers=headers, **args)
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(response.json(), {"detail": {"code": "employee_identity_required"}})
                        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_validation_rejects_coercion_and_never_echoes_private_input(self):
        malformed = [
            {"question": ""},
            {"question": " \t\n "},
            {"question": "x" * 1501},
            {"question": 12},
            {"question": "test", "limit": True},
            {"question": "test", "limit": "3"},
            {"question": "test", "limit": 3.0},
            {"question": "test", "limit": 0},
            {"question": "test", "limit": 11},
            {"question": "test", "as_of": "2026-02-29"},
            {"question": "test", "as_of": "20261128"},
            {"question": "test", "as_of": "2026-11-28T00:00:00"},
            {"question": "test", "as_of": 1764288000},
            {"question": "test", "source_type": "private-test-value"},
            {"question": "test", "private-test-value": "private-test-value"},
            {"question": "test", "employee_id": self.reviewer, "role_ids": ["role_admin"]},
            ["test"],
        ]
        with self.client() as client:
            for payload in malformed:
                with self.subTest(payload=repr(payload)[:70]):
                    response = client.post("/v1/search", headers=self.headers(), json=payload)
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(response.json()["detail"]["code"], "invalid_request")
                    self.assertNotIn("private-test-value", response.text)
                    self.assertEqual(response.headers["cache-control"], "no-store")
            response = client.post("/v1/search?role=admin", headers=self.headers(), json=GENERAL)
            self.assertEqual(response.status_code, 400)

    def test_json_media_type_size_and_malformed_body(self):
        with self.client() as client:
            wrong_type = client.post("/v1/search", headers={**self.headers(), "Content-Type": "text/plain"},
                                     content=json.dumps(GENERAL))
            self.assertEqual(wrong_type.status_code, 415)
            broken = client.post("/v1/search", headers={**self.headers(), "Content-Type": "application/json"},
                                 content='{"private-test-value":')
            self.assertEqual(broken.status_code, 422)
            self.assertNotIn("private-test-value", broken.text)
            too_big = client.post("/v1/search", headers={**self.headers(), "Content-Type": "application/json"},
                                  content=b" " * (MAX_JSON_BYTES + 1))
            self.assertEqual(too_big.status_code, 413)
            streamed = client.post("/v1/search", headers={**self.headers(), "Content-Type": "application/json"},
                                   content=iter([b" " * MAX_JSON_BYTES, b" "]))
            self.assertEqual(streamed.status_code, 413)
            for raw in ('{"question":"first","question":"second"}', '{"question":"x","limit":NaN}',
                        "[" * 2000 + "]" * 2000, b'{"question":"\xff"}'):
                invalid = client.post("/v1/search", headers={**self.headers(), "Content-Type": "application/json"},
                                      content=raw)
                self.assertEqual(invalid.status_code, 422)
                self.assertEqual(invalid.json()["detail"]["code"], "invalid_request")
            accepted = client.post("/v1/search",
                                   headers={**self.headers(), "Content-Type": "application/json; charset=UTF-8"},
                                   content=json.dumps(GENERAL))
            self.assertEqual(accepted.status_code, 200)

    def test_source_query_rejects_duplicate_dates_and_extra_params(self):
        with self.client() as client:
            url = self.source_url("doc_003")
            for query in ("?as_of=2026-11-28&as_of=2026-11-27", "?role=admin", "?as_of=20261128", "?as_of="):
                response = client.get(url + query, headers=self.headers())
                self.assertEqual(response.status_code, 422)

    def test_integrity_failure_returns_generic_unavailable_response(self):
        with tempfile.TemporaryDirectory() as directory:
            silver = Path(directory) / "silver"
            shutil.copytree(self.silver, silver)
            manifest = json.loads((silver / "manifest.json").read_bytes())
            entry = next(e for e in manifest["records"] if e["document_id"] == "doc_003")
            (silver / entry["path"]).write_text("private-test-value", encoding="utf-8")
            with self.client(silver=silver) as client:
                result = client.post("/v1/search", headers=self.headers(), json=GENERAL)
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json(), {"detail": {"code": "retrieval_unavailable"}})
                self.assertEqual(result.headers["cache-control"], "no-store")


class APIAccessTests(NexusAITestFixture):
    def test_allowed_source_and_denied_source_are_checked_over_http(self):
        with self.client() as client:
            allowed = client.post("/v1/search", headers=self.headers(self.reviewer), json=CASE)
            self.assertEqual(allowed.status_code, 200)
            ids = [item["citation"]["document_id"] for item in allowed.json()["sources"]]
            self.assertIn("doc_006", ids)
            self.assertEqual(client.get(self.source_url("doc_006"), headers=self.headers(self.reviewer)).status_code, 200)
            for actor in (self.ordinary, self.admin):
                denied = client.post("/v1/search", headers=self.headers(actor), json=CASE)
                self.assertEqual(denied.json()["status"], "insufficient_evidence")
                self.assertNotIn("doc_006", denied.text)
                unavailable = client.get(self.source_url("doc_006"), headers=self.headers(actor))
                missing = client.get(f"/v1/sources/doc_006/{UNKNOWN_VERSION}", headers=self.headers(actor))
                self.assertEqual((unavailable.status_code, unavailable.json()), (404, missing.json()))
                self.assertEqual(missing.status_code, 404)

    def test_parallel_alternating_employees_do_not_share_source_results(self):
        app = create_app(SilverSearch(self.silver, self.company))
        actors = [self.reviewer, self.ordinary, self.admin, self.reviewer, self.ordinary]
        expected = [200, 404, 404, 200, 404]

        def get_source(actor):
            with TestClient(app, base_url="http://127.0.0.1") as client:
                return client.get(self.source_url("doc_006"), headers=self.headers(actor)).status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            self.assertEqual(list(pool.map(get_source, actors)), expected)

    def test_named_hr_subject_can_open_their_record_while_peer_cannot(self):
        with self.client() as client:
            for actor, status in ((self.ordinary, 200), ("emp_008", 404)):
                result = client.get(self.source_url("doc_019"), headers=self.headers(actor))
                self.assertEqual(result.status_code, status)

    def test_historical_cutover_and_source_view_share_date_rules(self):
        with self.client() as client:
            old = self.source_url("doc_003", "historical")
            current = self.source_url("doc_003")
            question = {"question": "What Security approval applied to external AI client uploads?",
                        "source_type": "internal_policy", "limit": 1}
            cases = [
                ("2026-11-27", "historical", 200, 404),
                ("2026-11-28", "current", 404, 200),
            ]
            for day, edition, old_code, new_code in cases:
                result = client.post("/v1/search", headers=self.headers(), json=dict(question, as_of=day))
                payload = result.json()
                self.assertEqual(payload["as_of_date"], day)
                citation = payload["sources"][0]["citation"]
                self.assertEqual(citation["edition_status"], edition)
                self.assertEqual(client.get(old, headers=self.headers(), params={"as_of": day}).status_code, old_code)
                self.assertEqual(client.get(current, headers=self.headers(), params={"as_of": day}).status_code, new_code)
            self.assertEqual(client.get(old, headers=self.headers()).status_code, 404)

    def test_direct_section_and_source_response_omit_internal_metadata(self):
        with self.client() as client:
            response = client.post("/v1/search", headers=self.headers(), json={
                "question": "HIPAA administrative safeguards", "limit": 1,
            })
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["retrieval_strategy"], "exact_section")
            citation = body["sources"][0]["citation"]
            self.assertEqual(citation["locator"]["section_reference"], "§ 164.308")
            url = f"/v1/sources/{citation['document_id']}/{citation['version_id']}"
            source = client.get(url, headers=self.headers())
            self.assertEqual(source.status_code, 200)
            self.assertEqual(set(source.json()), {"citation", "sections"})
            for private_key in ("role_ids", "source_metadata", "dataset_sha256", "input_sha256"):
                self.assertNotIn(private_key, source.text)


class APIAnswerTests(NexusAITestFixture):
    def test_disabled_provider_returns_generic_503(self):
        with self.client() as client:
            result = client.post("/v1/answers", headers=self.headers(), json=GENERAL)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json(), {"detail": {"code": "generation_disabled"}})

    def test_generated_answer_carries_verifiable_source_and_excludes_unused_sources(self):
        model = Mock(model="fake-model")
        model.generate.return_value = {"status": "answered", "claims": [
            {"text": "Security and the client must both approve in writing.",
             "support": [{"evidence_id": 1, "quote": QUOTE}]},
        ]}
        with self.client(model) as client:
            result = client.post("/v1/answers", headers=self.headers(), json=GENERAL)
            self.assertEqual(result.status_code, 200)
            body = result.json()
            self.assertEqual(body["status"], "answered")
            self.assertEqual(body["model"], "fake-model")
            self.assertEqual(len(body["sources"]), 1)
            citation = body["sources"][0]["citation"]
            route = f"/v1/sources/{citation['document_id']}/{citation['version_id']}"
            self.assertEqual(client.get(route, headers=self.headers()).status_code, 200)
        request = model.generate.call_args.args[0]
        self.assertLessEqual(len(request["evidence"]), GENERAL["limit"])
        self.assertNotIn("employee_id", json.dumps(request))

    def test_abstention_paths_and_search_do_not_call_provider(self):
        model = Mock(model="fake-model")
        with self.client(model) as client:
            searches = [
                CASE,
                {"question": "How many days are left in my vacation balance?"},
                {"question": "45 CFR §§ 164.308 and 164.999"},
            ]
            for payload in searches:
                response = client.post("/v1/answers", headers=self.headers(), json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "insufficient_evidence")
            self.assertEqual(response.json()["reason"], "missing_requested_sections")
            self.assertEqual(response.json()["unmatched_section_references"], ["164.999"])
            self.assertEqual(client.post("/v1/search", headers=self.headers(), json=GENERAL).status_code, 200)
        model.generate.assert_not_called()

    def test_bad_citations_refusal_and_provider_errors(self):
        model = Mock(model="fake-model")
        with self.client(model) as client:
            for provider_value, reason in [
                (None, "incomplete_model_response"),
                ({"status": "answered", "claims": [{"text": "Fact", "support": [
                    {"evidence_id": 99, "quote": "a fabricated approval record"},
                ]}]}, "unverified_model_response"),
            ]:
                model.generate.return_value = provider_value
                result = client.post("/v1/answers", headers=self.headers(), json=GENERAL)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["reason"], reason)
                self.assertEqual(result.json()["sources"], [])
            for error, code, status in [
                (AnswerProviderUnavailable("private-test-value"), "answer_provider_unavailable", 503),
                (AnswerProviderFailed("private-test-value"), "answer_provider_failed", 502),
            ]:
                model.generate.side_effect = error
                result = client.post("/v1/answers", headers=self.headers(), json=GENERAL)
                self.assertEqual(result.status_code, status)
                self.assertEqual(result.json(), {"detail": {"code": code}})
                self.assertNotIn("private-test-value", result.text)

    def test_enabled_openai_without_key_does_not_affect_search(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}), self.client(OpenAIAnswerModel()) as client:
            self.assertEqual(client.post("/v1/search", headers=self.headers(), json=GENERAL).status_code, 200)
            result = client.post("/v1/answers", headers=self.headers(), json=GENERAL)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json()["detail"]["code"], "answer_provider_unavailable")
