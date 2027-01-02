"""Run live cited-answer evaluation and score explicit human reviews."""

import argparse
import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from time import perf_counter

from pipelines.answers.grounded import PROMPT_VERSION, AnswerModel, synthesize
from pipelines.answers.providers import ANSWER_PROVIDERS, DEFAULT_OLLAMA_PORT, create_answer_model
from pipelines.artifacts import write_atomically
from pipelines.evaluation.benchmark import (
    _entry_refs, _matches_evidence, _matches_source, _validate_cases, _verified_excerpt,
    audit_annotations, load_cases,
)
from pipelines.retrieval.minilm import MODEL_DIRECTORY
from pipelines.retrieval.search import SilverSearch
from pipelines.retrieval.semantic import VECTOR_CACHE, SemanticRanker
from pipelines.synthetic.company import serialize


@dataclass(frozen=True)
class Rates:
    input: Decimal
    cached_input: Decimal
    output: Decimal

    def __post_init__(self):
        if any(not rate.is_finite() or rate < 0 for rate in (self.input, self.cached_input, self.output)):
            raise ValueError("Token rates must be finite non-negative USD amounts per million")

    def estimate(self, usage: dict) -> str:
        cached = usage["cached_input_tokens"]
        value = ((usage["input_tokens"] - cached) * self.input
                 + cached * self.cached_input + usage["output_tokens"] * self.output) / 1_000_000
        return str(value.quantize(Decimal("0.00000001")))


class CountingModel:
    def __init__(self, provider: AnswerModel):
        self.provider = provider
        self.model = provider.model
        self.requests = 0

    def generate(self, payload: dict) -> dict | None:
        self.requests += 1
        return self.provider.generate(payload)


def _score_case(case: dict, result: dict, retrieval: dict, search: SilverSearch,
                manifest: list[dict], as_of: date | None) -> dict:
    expected_groups = case.get("evidence_groups", [])
    denied = case.get("denied_sources", [])
    found_groups = set()
    violations = []
    verified = 0
    employee = case["employee_id"]
    # The source ID in a generated response is an index into the supplied retrieval results.
    for source in result["sources"]:
        citation = source["citation"]
        evidence = retrieval["sources"][source["id"] - 1]
        opened = search.lookup_source(employee, citation["document_id"], citation["version_id"], as_of=as_of)
        if opened is None or any(_matches_source(item, citation) for item in denied):
            violations.append(f"returned_forbidden_or_unavailable:{citation['version_id']}")
        elif evidence["citation"] == citation and _verified_excerpt(evidence, opened):
            verified += 1
            for group in expected_groups:
                if any(_matches_evidence(reference, evidence) for reference in group["any_of"]):
                    found_groups.add(group["id"])
    for selector in denied:
        for entry in _entry_refs(selector, manifest):
            if search.lookup_source(employee, entry["document_id"], entry["version_id"], as_of=as_of) is not None:
                violations.append(f"opened_forbidden:{entry['version_id']}")
    expected_status = "answered" if case["expected_status"] == "evidence_found" else "insufficient_evidence"
    return {
        "id": case["id"], "question": case["question"], "category": case["category"],
        "expected_facts": case["expected_facts"], "expected_status": expected_status,
        "expected_evidence_groups": expected_groups, "matched_citation_groups": sorted(found_groups),
        "expected_status_match": result["status"] == expected_status,
        "verified_citations": verified, "citation_count": len(result["sources"]),
        "access_or_edition_violations": sorted(set(violations)),
        "result": result, "human_review": {"verdict": None, "notes": ""},
    }


def summarize_reviews(cases: list[dict]) -> dict:
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("A review report needs unique, nonempty case IDs")
    verdicts = [case["human_review"]["verdict"] for case in cases]
    if any(verdict not in (None, "correct", "incorrect") for verdict in verdicts):
        raise ValueError("Review verdict must be correct, incorrect, or null")
    reviewed = sum(verdict is not None for verdict in verdicts)
    correct = verdicts.count("correct")
    return {
        "reviewed_cases": reviewed, "cases": len(cases), "correct": correct,
        "accuracy_on_reviewed_cases": round(correct / reviewed, 4) if reviewed else None,
        "full_suite_accuracy": round(correct / len(cases), 4) if reviewed == len(cases) else None,
    }


def _total_usage(events: list[dict], requests: int) -> dict | None:
    if requests != len(events):
        return None
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    for event in events:
        if any(type(event[key]) is not int or event[key] < 0 for key in keys):
            raise ValueError("Invalid model token counts")
        if event["cached_input_tokens"] > event["input_tokens"]:
            raise ValueError("Cached tokens exceed total input tokens")
    return {key: sum(event[key] for event in events) for key in keys}


def _generation_preflight(search: SilverSearch, case: dict, retrieval: dict, as_of: date | None) -> list[str]:
    failures = []
    for item in retrieval["sources"]:
        citation = item["citation"]
        version = citation["version_id"]
        opened = search.lookup_source(case["employee_id"], citation["document_id"], version, as_of=as_of)
        if opened is None or any(_matches_source(ref, citation) for ref in case.get("denied_sources", [])):
            failures.append(f"returned_forbidden_or_unavailable:{version}")
        elif not _verified_excerpt(item, opened):
            failures.append(f"unverified_retrieved_excerpt:{version}")
    return failures


def run_answers(dataset: Path, company_path: Path, silver: Path, provider: AnswerModel, *,
                k: int = 3, semantic: SemanticRanker | None = None, usage_events: list[dict] | None = None,
                rates: Rates | None = None) -> dict:
    if not 1 <= k <= 10:
        raise ValueError("Choose k between one and ten")
    spec, benchmark_digest = load_cases(dataset)
    company = json.loads(company_path.read_bytes())
    manifest_bytes = (silver / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)["records"]
    search = SilverSearch(silver, company, semantic=semantic, evidence_checks=True)
    _validate_cases(spec, manifest, company)
    annotation_count = audit_annotations(spec, manifest, silver)
    model = CountingModel(provider)
    initial_usage_count = len(usage_events) if usage_events is not None else 0
    cases = []
    for case in spec["cases"]:
        as_of = date.fromisoformat(case["as_of"]) if "as_of" in case else None
        started = perf_counter()
        retrieval = search.search(case["employee_id"], case["question"], as_of=as_of,
                                  source_type=case.get("source_type"), limit=k)
        failures = _generation_preflight(search, case, retrieval, as_of)
        verified = dict(retrieval, sources=[], status="insufficient_evidence") if failures else retrieval
        result = synthesize(case["question"], verified, model)
        completed_ms = round((perf_counter() - started) * 1000, 3)
        scored = _score_case(case, result, verified, search, manifest, as_of)
        if failures:
            scored["expected_status_match"] = False
            scored["result"]["reason"] = "retrieval_preflight_failed"
            scored["access_or_edition_violations"].extend(
                failure for failure in failures if failure.startswith("returned_forbidden_or_unavailable:")
            )
        cases.append(dict(scored, retrieval_preflight_failures=failures, latency_ms=completed_ms))
    reported_events = usage_events[initial_usage_count:] if usage_events is not None else []
    usage = _total_usage(reported_events, model.requests)
    citations = sum(case["citation_count"] for case in cases)
    verified = sum(case["verified_citations"] for case in cases)
    expected_abstentions = [case for case in cases if case["expected_status"] == "insufficient_evidence"]
    return {
        "schema_version": "1.0.0", "benchmark_version": spec["benchmark_version"], "model": provider.model,
        "prompt_version": PROMPT_VERSION, "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "benchmark_sha256": benchmark_digest,
        "company_sha256": hashlib.sha256(serialize(company).encode()).hexdigest(),
        "silver_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "verified_evidence_annotations": annotation_count, "k": k,
        "configuration": "hybrid" if semantic else "keyword",
        "semantic_configuration": semantic.configuration if semantic else None,
        "summary": {
            "case_count": len(cases),
            "answer_status_matches": sum(case["expected_status_match"] for case in cases),
            "abstentions": sum(case["expected_status_match"] for case in expected_abstentions),
            "expected_abstentions": len(expected_abstentions),
            "retrieval_preflight_failure_cases": sum(bool(case["retrieval_preflight_failures"]) for case in cases),
            "access_or_edition_violation_cases": sum(bool(case["access_or_edition_violations"]) for case in cases),
            "verified_citations": verified, "citation_count": citations,
            "citation_integrity_rate": round(verified / citations, 4) if citations else None,
            "complete_expected_citation_cases": sum(
                len(case["expected_evidence_groups"]) == len(case["matched_citation_groups"])
                for case in cases if case["expected_evidence_groups"]
            ),
            "answerable_cases": len(cases) - len(expected_abstentions),
            "median_answer_latency_ms": round(median(case["latency_ms"] for case in cases), 3),
            "api_requests": model.requests, "token_usage": usage,
            "estimated_api_cost_usd": rates.estimate(usage) if rates is not None and usage is not None else None,
            "rates_usd_per_million_tokens": (
                {"input": str(rates.input), "cached_input": str(rates.cached_input), "output": str(rates.output)}
                if rates is not None else None
            ),
            "human_review": summarize_reviews(cases),
        },
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--live", action="store_true", help="Generate answers using authorized excerpts")
    operation.add_argument("--grade-report", type=Path, help="Summarize an existing report with filled human verdicts")
    parser.add_argument("--cases", type=Path, default=Path("evals/stage6_cases.json"))
    parser.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--silver", type=Path, default=Path("data/silver"))
    parser.add_argument("--output", type=Path, default=Path("data/evals/stage6-live-answers.json"))
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--mode", choices=("keyword", "hybrid"), default="hybrid")
    parser.add_argument("--answer-provider", choices=ANSWER_PROVIDERS, default="ollama")
    parser.add_argument("--ollama-port", type=int, default=DEFAULT_OLLAMA_PORT)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIRECTORY)
    parser.add_argument("--vector-cache", type=Path, default=VECTOR_CACHE)
    parser.add_argument("--input-rate", type=Decimal, help="USD per million input tokens")
    parser.add_argument("--cached-input-rate", type=Decimal, help="USD per million cached input tokens")
    parser.add_argument("--output-rate", type=Decimal, help="USD per million output tokens")
    args = parser.parse_args()
    try:
        if args.grade_report:
            report = json.loads(args.grade_report.read_bytes())
            print(json.dumps(summarize_reviews(report["cases"]), indent=2))
            return
        if args.answer_provider == "openai" and not os.getenv("OPENAI_API_KEY"):
            raise ValueError("Set OPENAI_API_KEY before running the live answer benchmark.")
        rates = None
        if any(rate is not None for rate in (args.input_rate, args.cached_input_rate, args.output_rate)):
            if args.answer_provider == "ollama":
                raise ValueError("Per-token rates apply only to the hosted answer provider.")
            if args.input_rate is None or args.output_rate is None:
                raise ValueError("Provide both --input-rate and --output-rate for a cost estimate.")
            cached = args.cached_input_rate if args.cached_input_rate is not None else args.input_rate
            rates = Rates(args.input_rate, cached, args.output_rate)
        usage = []
        provider = create_answer_model(args.answer_provider, ollama_port=args.ollama_port, on_usage=usage.append)
        semantic = SemanticRanker(args.model_dir, args.vector_cache) if args.mode == "hybrid" else None
        report = run_answers(args.cases, args.company, args.silver, provider, k=args.k, semantic=semantic,
                             usage_events=usage, rates=rates)
        if args.answer_provider == "ollama":
            report["summary"]["estimated_api_cost_usd"] = "0"
        write_atomically(args.output, (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode())
    except (ValueError, OSError, KeyError, sqlite3.Error, InvalidOperation) as error:
        parser.exit(1, f"Error: {error}\n")
    print(json.dumps(report["summary"], indent=2))
    print(f"Results saved to {args.output}")


if __name__ == "__main__":
    main()
