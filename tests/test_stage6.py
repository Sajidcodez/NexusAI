"""Verify suite reproducibility, answer scoring, and token accounting offline."""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from pipelines.evaluation.answers import Rates, _generation_preflight, _total_usage, run_answers, summarize_reviews
from pipelines.evaluation.benchmark import load_cases
from pipelines.ingestion.silver import Source, ingest
from pipelines.synthetic.company import generate_company, serialize
from pipelines.synthetic.documents import generate_documents


class Stage6SuiteTests(unittest.TestCase):
    def test_stage6_has_50_unique_labeled_cases(self):
        suite = Path(__file__).resolve().parents[1] / "evals" / "stage6_cases.json"
        spec, _ = load_cases(suite)
        self.assertEqual(len({case["id"] for case in spec["cases"]}), 50)
        self.assertTrue(any(case.get("denied_sources") for case in spec["cases"]))
        self.assertTrue(any(case.get("as_of") for case in spec["cases"]))

    def test_changing_an_included_case_changes_suite_fingerprint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            suite = root / "suite.json"
            child = root / "child.json"
            suite.write_text(json.dumps({"case_files": ["child.json"], "cases": [],
                                         "company_dataset_version": "1"}))
            child.write_text(json.dumps({"cases": [{"question": "Original"}], "company_dataset_version": "1"}))
            _, before = load_cases(suite)
            child.write_text(json.dumps({"cases": [{"question": "Changed"}], "company_dataset_version": "1"}))
            _, after = load_cases(suite)
            self.assertNotEqual(before, after)

    def test_human_verdicts_do_not_imply_accuracy_for_unreviewed_cases(self):
        cases = [{"id": "a", "human_review": {"verdict": "correct"}},
                 {"id": "b", "human_review": {"verdict": None}}]
        partial = summarize_reviews(cases)
        self.assertEqual(partial["accuracy_on_reviewed_cases"], 1)
        self.assertIsNone(partial["full_suite_accuracy"])
        cases[1]["human_review"]["verdict"] = "incorrect"
        self.assertEqual(summarize_reviews(cases)["full_suite_accuracy"], 0.5)

    def test_missing_usage_is_unknown_and_cached_tokens_are_not_double_charged(self):
        event = dict(input_tokens=1000, cached_input_tokens=200, output_tokens=100)
        self.assertIsNone(_total_usage([event], 2))
        rates = Rates(Decimal("2"), Decimal("1"), Decimal("5"))
        self.assertEqual(rates.estimate(_total_usage([event], 1)), "0.00230000")
        with self.assertRaises(ValueError):
            _total_usage([dict(event, cached_input_tokens=2000)], 1)

    def test_generation_preflight_rejects_forbidden_evidence_even_if_search_could_open_it(self):
        from unittest.mock import Mock

        candidate = {"excerpt": "Actual text", "citation": {"document_id": "doc_003", "version_id": "v1",
                                                            "edition_status": "historical"}}
        search = Mock()
        search.lookup_source.return_value = {"sections": [{"text": "Actual text"}]}
        case = {"employee_id": "emp_007", "denied_sources": [
            {"document_id": "doc_003", "edition": "historical"},
        ]}
        self.assertEqual(_generation_preflight(search, case, {"sources": [candidate]}, None),
                         ["returned_forbidden_or_unavailable:v1"])

    def test_answer_report_runs_against_verified_silver_and_never_calls_model_without_evidence(self):
        class Model:
            model = "test-model"

            def __init__(self):
                self.requests = []

            def generate(self, payload):
                self.requests.append(payload)
                return {"status": "answered", "claims": [
                    {"text": "Security and the client must approve the upload in writing.",
                     "support": [{"evidence_id": 1, "quote": "written Security and client approval"}]},
                ]}

        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            company = generate_company()
            company_path = workspace / "company.json"
            company_path.write_text(serialize(company))
            root = workspace / "synthetic"
            root.mkdir()
            metadata, body = next((m, b) for m, b in generate_documents(company)
                                  if m["document_id"] == "doc_003" and m["status"] == "draft")
            (root / "policy.md").write_text(body, encoding="utf-8")
            source = Source("doc_003", metadata["version_id"], "current", "md", root, "policy.md",
                            metadata["content_sha256"], metadata)
            silver = workspace / "silver"
            with patch("pipelines.ingestion.silver._bronze_sources", return_value=[source]):
                ingest(workspace, company_path, silver)
            expect = {"id": "written-approval", "any_of": [
                {"document_id": "doc_003", "contains": ["written Security and client approval"]},
            ]}
            spec = {"benchmark_version": "fixture", "company_dataset_version": company["dataset_version"], "cases": [
                {"id": "policy", "category": "policy", "employee_id": "emp_007",
                 "question": "What written Security and client approval is required for an external AI upload?",
                 "expected_status": "evidence_found", "expected_facts": "Require both written approvals.",
                 "evidence_groups": [expect]},
                {"id": "missing", "category": "unanswerable", "employee_id": "emp_007",
                 "question": "Which external AI vendors are approved?",
                 "expected_status": "insufficient_evidence", "expected_facts": "There is no approved vendor list."},
            ]}
            dataset = workspace / "cases.json"
            dataset.write_text(json.dumps(spec))
            model = Model()
            report = run_answers(dataset, company_path, silver, model)
            self.assertEqual(len(model.requests), 1)
            self.assertEqual(report["summary"]["answer_status_matches"], 2)
            self.assertEqual(report["summary"]["complete_expected_citation_cases"], 1)
            self.assertEqual(report["summary"]["verified_citations"], 1)
            self.assertEqual(report["summary"]["human_review"]["reviewed_cases"], 0)
            self.assertIsNone(report["summary"]["token_usage"])
            expect["any_of"][0]["contains"] = ["fabricated policy text"]
            dataset.write_text(json.dumps(spec))
            with self.assertRaisesRegex(ValueError, "expected evidence not found"):
                run_answers(dataset, company_path, silver, model)
            self.assertEqual(len(model.requests), 1)
