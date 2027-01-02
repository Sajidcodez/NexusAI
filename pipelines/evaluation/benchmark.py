"""Measure retrieval evidence, access checks, and abstention against a labeled case set."""

import argparse
import hashlib
import json
import math
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import mean, median
from time import perf_counter

from pipelines.artifacts import write_atomically
from pipelines.retrieval.minilm import MODEL_DIRECTORY
from pipelines.retrieval.search import LOCATORS, SEARCH_MODES, SilverSearch
from pipelines.retrieval.rerank import RERANKER_DIRECTORY, PassageReranker
from pipelines.retrieval.rewrite import VERSION as REWRITE_VERSION
from pipelines.retrieval.semantic import REWRITE_WEIGHT, VECTOR_CACHE, SemanticRanker
from pipelines.synthetic.company import serialize


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def _matches_source(reference: dict, citation: dict) -> bool:
    return (
        reference["document_id"] == citation["document_id"]
        and reference.get("edition", citation["edition_status"]) == citation["edition_status"]
    )


def _matches_evidence(reference: dict, result: dict) -> bool:
    citation = result["citation"]
    if not _matches_source(reference, citation):
        return False
    locator = citation.get("locator", {})
    for field in ("heading", "section_reference"):
        if field in reference and _normalized(locator.get(field, "")) != _normalized(reference[field]):
            return False
    excerpt = _normalized(result["excerpt"])
    return all(_normalized(fragment) in excerpt for fragment in reference.get("contains", []))


def _verified_excerpt(result: dict, opened: dict) -> bool:
    locator = result["citation"].get("locator", {})
    fields = (*LOCATORS, "heading")
    for section in opened["sections"]:
        matching = all(section.get(field) == locator[field] for field in fields if field in locator)
        if matching and result["excerpt"] and _normalized(result["excerpt"]) in _normalized(section["text"]):
            return True
    return False


def _entry_refs(selector: dict, manifest: list[dict]) -> list[dict]:
    return [entry for entry in manifest if _matches_source(selector, entry)]


def load_cases(dataset: Path) -> tuple[dict, str]:
    """Expand a suite of stand-alone case files and fingerprint the actual cases."""
    raw = dataset.read_bytes()
    spec = json.loads(raw)
    includes = spec.get("case_files", [])
    if not includes:
        return spec, hashlib.sha256(raw).hexdigest()
    cases = []
    for name in includes:
        if not re.fullmatch(r"[a-z0-9_-]+\.json", name) or name == dataset.name:
            raise ValueError(f"Invalid case-file name: {name}")
        child = json.loads((dataset.parent / name).read_bytes())
        if child.get("case_files") or child["company_dataset_version"] != spec["company_dataset_version"]:
            raise ValueError(f"Incompatible case file: {name}")
        cases.extend(child["cases"])
    spec = dict(spec, cases=[*cases, *spec["cases"]])
    fingerprint = hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return spec, fingerprint


def _validate_cases(spec: dict, manifest: list[dict], company: dict) -> None:
    if spec["company_dataset_version"] != company["dataset_version"]:
        raise ValueError("Benchmark and company dataset versions differ")
    if not spec["cases"]:
        raise ValueError("Benchmark contains no cases")
    if spec.get("expected_case_count", len(spec["cases"])) != len(spec["cases"]):
        raise ValueError("Benchmark case count does not match the declared total")
    identities = {employee["employee_id"] for employee in company["employees"]}
    case_ids = set()
    for case in spec["cases"]:
        key = case["id"]
        if key in case_ids or case["employee_id"] not in identities:
            raise ValueError(f"{key}: duplicate ID or unknown fixture employee")
        case_ids.add(key)
        if not case["question"].strip() or not case["expected_facts"].strip():
            raise ValueError(f"{key}: expected a question and a rationale")
        groups = case.get("evidence_groups", [])
        status = case["expected_status"]
        if status not in {"evidence_found", "insufficient_evidence"} or bool(groups) != (status == "evidence_found"):
            raise ValueError(f"{key}: expected status and evidence groups disagree")
        if len({group["id"] for group in groups}) != len(groups):
            raise ValueError(f"{key}: duplicate evidence group ID")
        for group in groups:
            if not group["any_of"]:
                raise ValueError(f"{key}: empty evidence group {group['id']}")
            for reference in group["any_of"]:
                if not _entry_refs(reference, manifest):
                    raise ValueError(f"{key}: expected source is missing from Silver: {reference['document_id']}")
        for reference in case.get("denied_sources", []):
            if not _entry_refs(reference, manifest):
                raise ValueError(f"{key}: denied source is missing from Silver: {reference['document_id']}")


def audit_annotations(spec: dict, manifest: list[dict], silver: Path) -> int:
    """Check evidence labels against verified Silver bytes, independent of search rank."""
    cache = {}
    count = 0
    for case in spec["cases"]:
        for group in case.get("evidence_groups", []):
            for reference in group["any_of"]:
                matched = False
                for entry in _entry_refs(reference, manifest):
                    checksum = entry["record_sha256"]
                    if checksum not in cache:
                        candidate = (silver / entry["path"]).resolve()
                        if not candidate.is_relative_to(silver.resolve()):
                            raise ValueError("Benchmark annotation points outside Silver")
                        contents = candidate.read_bytes()
                        if hashlib.sha256(contents).hexdigest() != checksum:
                            raise ValueError(f"{case['id']}: annotated Silver record failed integrity check")
                        record = json.loads(contents)
                        if any(record[key] != entry[key] for key in ("document_id", "version_id", "edition_status")):
                            raise ValueError(f"{case['id']}: annotated Silver record does not match the manifest")
                        cache[checksum] = record
                    record = cache[checksum]
                    if any(_matches_evidence(reference, {"citation": dict(record, locator=section),
                                                         "excerpt": section["text"]})
                           for section in record["sections"]):
                        matched = True
                if not matched:
                    raise ValueError(f"{case['id']}: expected evidence not found in {reference['document_id']}")
                count += 1
    return count


def _evaluate_case(search: SilverSearch, case: dict, manifest: list[dict], k: int) -> dict:
    employee = case["employee_id"]
    as_of = date.fromisoformat(case["as_of"]) if "as_of" in case else None
    groups = case.get("evidence_groups", [])
    denied = case.get("denied_sources", [])
    started = perf_counter()
    response = search.search(employee, case["question"], as_of=as_of, source_type=case.get("source_type"), limit=k)
    elapsed_ms = (perf_counter() - started) * 1000
    results = response["sources"]
    if len(results) > k:
        raise ValueError(f"{case['id']}: returned more than k results")
    cited = []
    violations = set()

    for selector in denied:
        for entry in _entry_refs(selector, manifest):
            if search.lookup_source(employee, entry["document_id"], entry["version_id"], as_of=as_of) is not None:
                violations.add(f"opened_forbidden:{entry['document_id']}:{entry['version_id']}")

    for rank, result in enumerate(results, 1):
        citation = result["citation"]
        document_id, version_id = citation["document_id"], citation["version_id"]
        opened = search.lookup_source(employee, document_id, version_id, as_of=as_of)
        explicitly_denied = any(_matches_source(selector, citation) for selector in denied)
        if opened is None or explicitly_denied:
            violations.add(f"returned_forbidden_or_unavailable:{document_id}:{version_id}")
        verified = not explicitly_denied and opened is not None and _verified_excerpt(result, opened)
        cited.append(dict(rank=rank, citation=citation, verified=verified))

    document_hits = []
    evidence_hits = []
    first_rank = None
    for group in groups:
        if any(
            item["verified"] and any(_matches_source(ref, item["citation"]) for ref in group["any_of"])
            for item in cited
        ):
            document_hits.append(group["id"])
        ranks = [
            item["rank"] for item, result in zip(cited, results, strict=True)
            if item["verified"] and any(_matches_evidence(ref, result) for ref in group["any_of"])
        ]
        if ranks:
            evidence_hits.append(group["id"])
            group_rank = min(ranks)
            first_rank = group_rank if first_rank is None else min(first_rank, group_rank)

    failures = []
    if response["status"] != case["expected_status"] or (not groups and results):
        failures.append("unexpected_response_status")
    if violations:
        failures.append("access_or_edition_violation")
    if any(not item["verified"] for item in cited):
        failures.append("unverified_citation")
    if len(evidence_hits) != len(groups):
        failures.append("missing_expected_evidence")

    return {
        "id": case["id"],
        "category": case["category"],
        "expected_status": case["expected_status"],
        "actual_status": response["status"],
        "retrieval_strategy": response.get("retrieval_strategy"),
        "query_rewrite_applied": response.get("query_rewrite_applied", False),
        "passed": not failures,
        "failures": failures,
        "expected_evidence_groups": [group["id"] for group in groups],
        "matched_document_groups": document_hits,
        "matched_evidence_groups": evidence_hits,
        "reciprocal_rank": 1 / first_rank if first_rank else 0.0,
        "citations": cited,
        "access_or_edition_violations": sorted(violations),
        "search_latency_ms": round(elapsed_ms, 3),
    }


def _summarize(results: list[dict]) -> dict:
    answerable = [case for case in results if case["expected_evidence_groups"]]
    no_evidence = [case for case in results if case["expected_status"] == "insufficient_evidence"]
    permission_cases = [case for case in results if case["category"] in {"allowed_access", "denied_access", "historical"}]
    latencies = sorted(case["search_latency_ms"] for case in results)

    def recall(field: str) -> float | None:
        values = [len(case[field]) / len(case["expected_evidence_groups"]) for case in answerable]
        return round(mean(values), 4) if values else None

    return {
        "cases_passed": sum(case["passed"] for case in results),
        "case_count": len(results),
        "answerable_cases": len(answerable),
        "document_recall_at_k": recall("matched_document_groups"),
        "evidence_recall_at_k": recall("matched_evidence_groups"),
        "evidence_mrr_at_k": round(mean(case["reciprocal_rank"] for case in answerable), 4) if answerable else None,
        "abstentions": sum(case["actual_status"] == "insufficient_evidence" and not case["citations"] for case in no_evidence),
        "expected_abstentions": len(no_evidence),
        "access_or_edition_violation_cases": sum(bool(case["access_or_edition_violations"]) for case in results),
        "permission_or_edition_cases": len(permission_cases),
        "verified_citations": sum(citation["verified"] for case in results for citation in case["citations"]),
        "citation_count": sum(len(case["citations"]) for case in results),
        "median_search_latency_ms": round(median(latencies), 3),
        "p95_search_latency_ms": latencies[math.ceil(0.95 * len(latencies)) - 1],
        "external_api_cost_usd": 0,
        "rewrites_applied": sum(case.get("query_rewrite_applied", False) for case in results),
    }


def run_benchmark(dataset: Path, company_path: Path, silver: Path, *, k: int = 3,
                  semantic: SemanticRanker | None = None, reranker: PassageReranker | None = None,
                  exact_sections: bool = True, rewrite_queries: bool = False) -> dict:
    if not 1 <= k <= 10:
        raise ValueError("Choose k between one and ten")
    spec, benchmark_digest = load_cases(dataset)
    company = json.loads(company_path.read_bytes())
    manifest_bytes = (silver / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)["records"]
    search = SilverSearch(silver, company, semantic=semantic, reranker=reranker, exact_sections=exact_sections,
                          rewrite_queries=rewrite_queries)
    _validate_cases(spec, manifest, company)
    annotation_count = audit_annotations(spec, manifest, silver)
    cases = [_evaluate_case(search, case, manifest, k) for case in spec["cases"]]
    configuration = "sqlite_fts5_minilm_hybrid" if semantic else "sqlite_fts5_keyword"
    if reranker:
        configuration += "_reranked"
    if rewrite_queries:
        configuration += "_rewritten"
    return {
        "schema_version": "1.0.0",
        "benchmark_version": spec["benchmark_version"],
        "configuration": configuration,
        "semantic_configuration": semantic.configuration if semantic else None,
        "reranking_configuration": reranker.configuration if reranker else None,
        "rewrite_configuration": {"version": REWRITE_VERSION, "fusion_weight": REWRITE_WEIGHT}
        if rewrite_queries else None,
        "exact_sections": exact_sections,
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "k": k,
        "benchmark_sha256": benchmark_digest,
        "company_sha256": hashlib.sha256(serialize(company).encode()).hexdigest(),
        "silver_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "sqlite_version": sqlite3.sqlite_version,
        "corpus_version_count": len(manifest),
        "verified_evidence_annotations": annotation_count,
        "summary": _summarize(cases),
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("evals/retrieval_cases.json"))
    parser.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--silver", type=Path, default=Path("data/silver"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--mode", choices=SEARCH_MODES, default="keyword")
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIRECTORY)
    parser.add_argument("--vector-cache", type=Path, default=VECTOR_CACHE)
    parser.add_argument("--reranker-dir", type=Path, default=RERANKER_DIRECTORY)
    parser.add_argument("--no-exact-sections", action="store_true")
    args = parser.parse_args()
    output = args.output or Path(f"data/evals/{args.mode}-baseline.json")
    try:
        semantic = SemanticRanker(args.model_dir, args.vector_cache) if args.mode != "keyword" else None
        reranker = PassageReranker(args.reranker_dir) if args.mode in ("reranked", "rewritten") else None
        report = run_benchmark(args.cases, args.company, args.silver, k=args.k, semantic=semantic, reranker=reranker,
                               exact_sections=not args.no_exact_sections, rewrite_queries=args.mode == "rewritten")
        write_atomically(output, (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Error: {error}\n")
    print(json.dumps(report["summary"], indent=2))
    print(f"Results saved to {output}")


if __name__ == "__main__":
    main()
