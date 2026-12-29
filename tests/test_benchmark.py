import unittest

from pipelines.evaluation.benchmark import _evaluate_case, _summarize


class FakeSearch:
    def __init__(self, results, readable, status="evidence_found"):
        self.results = results
        self.readable = readable
        self.status = status

    def search(self, employee, question, *, as_of, source_type, limit):
        return {"status": self.status, "sources": self.results}

    def lookup_source(self, employee, document_id, version_id, *, as_of):
        return self.readable.get((document_id, version_id))


def citation(document="doc_006", version="example"):
    return {"document_id": document, "version_id": version, "edition_status": "current",
            "locator": {"heading": "Decision"}}


class BenchmarkTests(unittest.TestCase):
    def test_right_document_with_wrong_passage_does_not_get_evidence_credit(self):
        entry = citation()
        passages = {"sections": [{"heading": "Decision", "text": "Security put the request on hold."}]}
        base = {"id": "approval", "category": "policy", "employee_id": "emp_007", "question": "Approval?",
                "expected_status": "evidence_found"}
        good = {"id": "hold", "any_of": [{"document_id": "doc_006", "contains": ["on hold"]}]}
        missing = {"id": "scope", "any_of": [{"document_id": "doc_006", "contains": ["written client approval"]}]}
        search = FakeSearch([{"citation": entry, "excerpt": "Security put the request on hold."}],
                            {("doc_006", "example"): passages})
        result = _evaluate_case(search, dict(base, evidence_groups=[good, missing]), [entry], 3)
        summary = _summarize([result])
        self.assertEqual(summary["document_recall_at_k"], 1)
        self.assertEqual(summary["evidence_recall_at_k"], 0.5)
        self.assertEqual(summary["evidence_mrr_at_k"], 1)
        self.assertEqual(result["failures"], ["missing_expected_evidence"])

    def test_direct_open_violation_fails_even_when_search_abstains(self):
        entry = citation()
        case = {"id": "denied", "category": "denied_access", "employee_id": "emp_007",
                "question": "Approval?", "expected_status": "insufficient_evidence",
                "denied_sources": [{"document_id": "doc_006"}]}
        search = FakeSearch([], {("doc_006", "example"): {"sections": []}}, "insufficient_evidence")
        result = _evaluate_case(search, case, [entry], 3)
        self.assertFalse(result["passed"])
        self.assertEqual(result["access_or_edition_violations"], ["opened_forbidden:doc_006:example"])
