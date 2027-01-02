import hashlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock

from pipelines.answers.grounded import synthesize
from pipelines.retrieval.search import SilverSearch
from pipelines.synthetic.company import generate_company, serialize


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.silver = Path(temporary.name)
        self.company = generate_company()
        self.entries = []
        self.company_hash = self.digest(serialize(self.company).encode())

    @staticmethod
    def digest(value):
        return hashlib.sha256(value).hexdigest()

    def add_record(self, document_id, version_id, sections, *, historical=False,
                   roles=(), external=False, effective="2026-11-28", expiry=None,
                   knowledge_type=None, title=None):
        access = dict(audience="public" if external else ("restricted" if roles else "all_employees"),
                      role_ids=list(roles), department_ids=[], employee_ids=[])
        metadata = {
            "effective_date": effective, "expiry_date": expiry, "publication_date": "2024-02-26",
            "source_url": "https://example.com/publication" if external else None,
            "resolved_url": "https://example.com/original.pdf" if external else None,
            "provenance": {"dataset_sha256": self.company_hash}, "access": access,
        }
        status = "historical" if historical else "current"
        record = dict(document_id=document_id, version_id=version_id, edition_status=status,
                      is_synthetic=not external, access=access, title=title or document_id, source_metadata=metadata,
                      knowledge_type=knowledge_type or ("guidance" if external else "internal_policy"),
                      sections=sections)
        payload = json.dumps(record).encode()
        input_hash, checksum = self.digest(version_id.encode()), self.digest(payload)
        relative = Path("records", document_id, input_hash, f"{checksum}.json")
        path = self.silver / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(payload)
        self.entries.append(dict(document_id=document_id, version_id=version_id, edition_status=status,
                                 input_sha256=input_hash, record_sha256=checksum, path=relative.as_posix()))
        return path

    def service(self):
        (self.silver / "manifest.json").write_text(
            json.dumps({"schema_version": "1.0.0", "records": self.entries}), encoding="utf-8"
        )
        return SilverSearch(self.silver, self.company)

    def test_restricted_record_cannot_be_found_or_opened(self):
        self.add_record("doc_005", "restricted", [{"text": "Obsidian renewal was suspended."}],
                        roles=["role_compliance"])
        service = self.service()
        employee = next(e for e in self.company["employees"] if e["role_ids"] == ["role_employee"])
        admin = next(e for e in self.company["employees"] if set(e["role_ids"]) == {"role_employee", "role_admin"})
        compliance = next(e for e in self.company["employees"] if "role_compliance" in e["role_ids"])
        for identity in (employee, admin):
            person = identity["employee_id"]
            self.assertEqual(service.search(person, "Obsidian renewal")["status"], "insufficient_evidence")
            self.assertIsNone(service.lookup_source(person, "doc_005", "restricted"))
        person = compliance["employee_id"]
        self.assertEqual(service.search(person, "Obsidian renewal")["sources"][0]["citation"]["document_id"], "doc_005")
        self.assertIsNotNone(service.lookup_source(person, "doc_005", "restricted"))

    def test_company_directory_questions_respect_access_and_ignore_unrelated_passages(self):
        portfolio = "| Aster Vale Health | Healthcare |\n| Iris Beacon Health | Healthcare |"
        self.add_record("doc_005", "restricted", [
            {"heading": "2. Client portfolio and accountable contacts", "text": portfolio},
            {"heading": "Project closure", "text": "Clients must review project closure and availability."},
        ], roles=["role_compliance"])
        self.add_record("public-fixture", "current", [
            {"text": "Clients and available projects are operating-system connections and packages."},
        ], external=True)
        service = self.service()
        compliance = next(e["employee_id"] for e in self.company["employees"] if "role_compliance" in e["role_ids"])
        for employee in ("emp_007", compliance):
            for question in ("What projects are available?", "Who are all the clients and what projects are available?"):
                with self.subTest(employee=employee, question=question):
                    self.assertEqual(service.search(employee, question)["sources"], [])
        self.assertEqual(service.search("emp_007", "Client portfolio")["sources"], [])
        self.assertEqual(service.search(compliance, "Client portfolio", source_type="guidance")["sources"], [])
        result = service.search(compliance, "Client portfolio")
        self.assertEqual([source["excerpt"] for source in result["sources"]], [portfolio])

    def test_employee_roster_is_complete_cited_and_scoped_to_the_snapshot(self):
        roster = "## Employee roster\n\n" + "\n".join(f"- {e['employee_id']}" for e in self.company["employees"])
        self.add_record("doc_031", "roster", [{"heading": "Employee roster", "text": roster}],
                        effective="2026-12-28", knowledge_type="internal_reference")
        service = self.service()
        result = service.search("emp_007", "Who are all the employees?", limit=1)
        self.assertEqual(result["sources"][0]["excerpt"], roster)
        self.assertEqual(result["sources"][0]["citation"]["document_id"], "doc_031")
        self.assertIsNotNone(service.lookup_source("emp_007", "doc_031", "roster"))
        model = Mock()
        answer = synthesize("Who are all the employees?", result, model)
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(answer["answer"].splitlines()[-1], "- emp_100")
        model.generate.assert_not_called()
        self.assertEqual(service.search("emp_007", "Who are all the employees?", source_type="guidance")["sources"], [])
        self.assertEqual(service.search("emp_007", "Who are all the employees?", as_of=date(2026, 12, 27))["sources"], [])
        self.assertEqual(service.search("emp_007", "Which employees are eligible for paid leave?")["sources"], [])

    def test_switches_editions_at_effective_date_and_excludes_successor_excerpt(self):
        self.add_record("doc_003", "archived", [
            {"heading": "Archived fictional rule", "text": "External AI uploads required written Security approval."},
            {"heading": "Successor rule", "text": "External AI uploads require written client and Security approval."},
        ], historical=True, effective="2026-08-30", expiry="2026-11-28")
        self.add_record("doc_003", "current", [
            {"heading": "Current rule", "text": "External AI uploads require written client and Security approval."},
        ])
        service = self.service()
        for day, expected in [(None, "current"), (date(2026, 11, 28), "current"), (date(2026, 11, 27), "archived")]:
            result = service.search("emp_007", "External AI uploads written Security approval", as_of=day)
            self.assertEqual(len(result["sources"]), 1)
            self.assertEqual(result["sources"][0]["citation"]["version_id"], expected)
            if expected == "archived":
                self.assertNotIn("client", result["sources"][0]["excerpt"])
        self.assertIsNone(service.lookup_source("emp_007", "doc_003", "archived"))
        self.assertIsNotNone(service.lookup_source("emp_007", "doc_003", "archived", as_of=date(2026, 10, 1)))

    def test_public_citation_preserves_page_and_out_of_scope_query_abstains(self):
        self.add_record("nist-fixture", "public", [{"page": 7, "text": "Risk profiles organize cybersecurity outcomes."}],
                        external=True)
        service = self.service()
        found = service.search("emp_007", "risk profiles cybersecurity", source_type="guidance")
        citation = found["sources"][0]["citation"]
        self.assertEqual(citation["source_url"], "https://example.com/original.pdf#page=7")
        self.assertEqual(citation["locator"], {"page": 7})
        self.assertFalse(citation["is_synthetic"])
        for query in ('Who won the Wimbledon final?', '"OR" ::::: *', 'final tennis singles profiles?'):
            self.assertEqual(service.search("emp_007", query)["status"], "insufficient_evidence")

    def test_invalid_identity_and_tampered_record_are_rejected(self):
        artifact = self.add_record("doc_003", "current", [{"text": "External AI approval."}])
        service = self.service()
        with self.assertRaisesRegex(ValueError, "Unknown"):
            service.search("emp_999", "External AI")
        artifact.write_text("{}")
        with self.assertRaisesRegex(ValueError, "integrity"):
            service.search("emp_007", "External AI")

    def test_hybrid_ranks_only_authorized_current_passages(self):
        self.add_record("doc_002", "current", [{"text": "Managers authorize expenses above the limit."}])
        self.add_record("doc_005", "restricted", [{"text": "Confidential purchase approval."}],
                        roles=["role_compliance"])
        self.add_record("doc_003", "archived", [{"heading": "Archived fictional rule", "text": "Past rule."}],
                        historical=True, effective="2026-08-30", expiry="2026-11-28")
        self.service()
        semantic = Mock()
        semantic.rank.return_value = [1]
        reranker = Mock()
        reranker.rank.return_value = [1]
        service = SilverSearch(self.silver, self.company, semantic=semantic, reranker=reranker)
        result = service.search("emp_007", "Do I need my boss to sign off?")
        self.assertEqual(result["sources"][0]["citation"]["document_id"], "doc_002")
        _, documents, rows = semantic.rank.call_args.args
        self.assertEqual([record["document_id"] for record in documents], ["doc_002"])
        self.assertEqual(len(rows), 1)
        _, ranks, reranking_rows = reranker.rank.call_args.args
        self.assertEqual(ranks, [1])
        self.assertEqual(reranking_rows, rows)

    def test_exact_regulation_heading_and_section_number_skip_broader_search(self):
        sections = [
            {"heading": "§ 164.304 Definitions.", "section_reference": "§ 164.304",
             "text": "Definitions: technical safeguards are used in connection with administrative safeguards."},
            {"heading": "§ 164.308 Administrative safeguards.", "section_reference": "§ 164.308",
             "text": "The entity designates responsibility for the security program under this administrative safeguards section."},
            {"heading": "§ 164.312 Technical safeguards.", "section_reference": "§ 164.312",
             "text": "The entity implements technical controls to manage access under this technical safeguards section."},
        ]
        self.add_record("us-hipaa-security-rule", "published", sections, external=True,
                        knowledge_type="regulation", title="45 CFR Part 164 — Security Standards")
        self.service()
        semantic, reranker = Mock(), Mock()
        service = SilverSearch(self.silver, self.company, semantic=semantic, reranker=reranker)
        for query, references in [
            ("Where does the HIPAA rule cover administrative safeguards?", ["§ 164.308"]),
            ("45 CFR §§ 164.308 and 164.312", ["§ 164.308", "§ 164.312"]),
            ("What is in 45 C.F.R. sec. 164.308(a)(1)?", ["§ 164.308"]),
        ]:
            with self.subTest(query=query):
                result = service.search("emp_007", query)
                self.assertEqual(result["retrieval_strategy"], "exact_section")
                self.assertCountEqual(
                    [source["citation"]["locator"]["section_reference"] for source in result["sources"]],
                    references,
                )
        semantic.rank.assert_not_called()
        reranker.rank.assert_not_called()

    def test_unavailable_explicit_section_does_not_return_adjacent_section(self):
        self.add_record("us-hipaa-security-rule", "published", [
            {"heading": "§ 164.308 Administrative safeguards.", "section_reference": "§ 164.308",
             "text": "The entity designates a security official under this section."},
        ], external=True, knowledge_type="regulation", title="45 CFR Part 164 — Security Standards")
        service = self.service()
        for query, absent in [("HIPAA § 164.999", ["164.999"]), ("42 CFR 164.308", ["164.308"])]:
            result = service.search("emp_007", query)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertEqual(result["unmatched_section_references"], absent)
        partial = service.search("emp_007", "45 CFR §§ 164.308 and 164.999")
        self.assertEqual(partial["unmatched_section_references"], ["164.999"])
        self.assertEqual(len(partial["sources"]), 1)

    def test_generation_can_require_evidence_checks_with_keyword_ranker(self):
        self.add_record("doc_002", "current", [
            {"heading": "Annual paid leave", "text": "Full-time employees get 20 vacation days. "
                                                    "Personal vacation balances are not tracked."},
        ])
        self.service()
        search = SilverSearch(self.silver, self.company, evidence_checks=True)
        result = search.search("emp_007", "What is my personal remaining vacation balance?")
        self.assertEqual(result["status"], "insufficient_evidence")

    def test_rewrite_filters_access_and_passes_the_policy_query_to_reranking(self):
        self.add_record("doc_002", "current", [
            {"heading": "Expenses and purchases",
             "text": "Expenses above USD 500 require written manager approval before purchase."},
        ])
        self.add_record("doc_005", "restricted", [
            {"text": "Expense purchase written manager approval before purchase is confidential."},
        ], roles=["role_compliance"])
        self.service()
        reranker = Mock()
        reranker.rank.side_effect = lambda question, ranks, rows: ranks
        service = SilverSearch(self.silver, self.company, rewrite_queries=True, reranker=reranker)
        result = service.search("emp_007", "Do I need my boss to sign off before I buy gear priced at 820 dollars?",
                                source_type="internal_policy")
        self.assertTrue(result["query_rewrite_applied"])
        self.assertEqual([item["citation"]["document_id"] for item in result["sources"]], ["doc_002"])
        question, _, rows = reranker.rank.call_args.args
        self.assertIn("written manager approval", question)
        self.assertTrue(all("confidential" not in row[-1] for row in rows))

    def test_rewrite_keeps_personal_evidence_requirements(self):
        self.add_record("doc_002", "current", [{"text": "Full-time employees get 20 paid leave days."}])
        self.service()
        service = SilverSearch(self.silver, self.company, rewrite_queries=True)
        answer = service.search("emp_007", "How many of my PTO days are left?")
        self.assertEqual(answer["status"], "insufficient_evidence")
