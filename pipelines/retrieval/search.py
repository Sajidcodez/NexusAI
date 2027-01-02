"""Search the published Silver corpus as a fictional Meridian employee."""

import argparse
import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, get_args
from urllib.parse import quote, urldefrag

from pipelines.answers.ollama_provider import DEFAULT_OLLAMA_PORT
from pipelines.answers.providers import ANSWER_PROVIDERS, create_answer_model
from pipelines.retrieval.directory import DirectoryQuery, directory_queries
from pipelines.retrieval.evidence import EvidenceRequirement, requirement_for
from pipelines.retrieval.minilm import MODEL_DIRECTORY
from pipelines.retrieval.rerank import RERANKER_DIRECTORY, PassageReranker
from pipelines.retrieval.rewrite import rewrite_query
from pipelines.retrieval.sections import matching_sections, section_query
from pipelines.retrieval.semantic import VECTOR_CACHE, SemanticRanker, fuse
from pipelines.synthetic.company import serialize, validate_company
from pipelines.synthetic.documents import COMPANY_DIRECTORY_ID, EMPLOYEE_DIRECTORY_ID, PROJECT_DIRECTORY_ID, can_read

WORDS = re.compile(r"[^\W_]+", re.UNICODE)
STOP_WORDS = set("""
a about am an and any are as at be been by can could did do does for from had has have how i
in into is it its me my of on or our should so that the their them these they this to up us
was we were what when where which who why will with would you your please tell explain find
""".split())
LOCATORS = ("page", "section_reference", "anchor", "start_line")
SourceType = Literal["internal_reference", "internal_policy", "internal_record",
                     "regulation", "guidance", "vendor_documentation"]
SOURCE_TYPES = get_args(SourceType)
SEARCH_MODES = ("keyword", "hybrid", "reranked", "rewritten")
FULL_HASH = re.compile(r"[a-f0-9]{64}")
DOCUMENT_ID = re.compile(r"[a-z0-9_-]+")


def _terms(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(word for word in WORDS.findall(text.lower()) if word not in STOP_WORDS))


def _passages(text: str):
    """Preserve source wording and bound passages to around one paragraph."""
    for paragraph in re.split(r"\n\s*\n", text):
        words = paragraph.split()
        if not words:
            continue
        start = 0
        while start < len(words):
            end = min(start + 100, len(words))
            yield " ".join(words[start:end])
            if end == len(words):
                break
            start = end - 20


@dataclass(frozen=True)
class SearchContext:
    employee_id: str
    as_of: date
    historical_query: bool


def _eligible(record: dict, company: dict, context: SearchContext) -> bool:
    metadata = record["source_metadata"]
    if record["is_synthetic"]:
        if not can_read(record, company, context.employee_id):
            return False
        if record["edition_status"] == "historical" and not context.historical_query:
            return False
        effective = date.fromisoformat(metadata["effective_date"])
        expiry = metadata["expiry_date"]
        return effective <= context.as_of and (expiry is None or context.as_of < date.fromisoformat(expiry))
    if record["access"]["audience"] != "public":
        return False
    published = metadata["publication_date"]
    return not context.historical_query or (
        published is not None and date.fromisoformat(published) <= context.as_of
    )


def _searchable_section(record: dict, section: dict) -> bool:
    if record["edition_status"] != "historical":
        return True
    # The archived fixture prints the successor text for comparison. Only its
    # explicitly identified earlier rule is evidence of the historical rule.
    return record["document_id"] == "doc_003" and section.get("heading") == "Archived fictional rule"


def _citation(record: dict, locator: dict) -> dict:
    meta = record["source_metadata"]
    url = meta.get("source_url")
    if "page" in locator and "resolved_url" in meta:
        url = f"{urldefrag(meta['resolved_url']).url}#page={locator['page']}"
    elif url and "anchor" in locator:
        url = f"{urldefrag(url).url}#{quote(locator['anchor'])}"
    return {
        "document_id": record["document_id"],
        "version_id": record["version_id"],
        "title": record["title"],
        "knowledge_type": record["knowledge_type"],
        "is_synthetic": record["is_synthetic"],
        "edition_status": record["edition_status"],
        "effective_date": meta.get("effective_date"),
        "publication_date": meta.get("publication_date"),
        "edition": meta.get("edition"),
        "source_url": url,
        "locator": locator,
    }


class SilverSearch:
    def __init__(self, silver: Path, company: dict, *, semantic: SemanticRanker | None = None,
                 reranker: PassageReranker | None = None, exact_sections: bool = True,
                 evidence_checks: bool = False, rewrite_queries: bool = False,
                 project_planner: Callable[[str], dict | None] | None = None):
        validate_company(company)
        self.silver = silver
        self.company = company
        self.semantic = semantic
        self.reranker = reranker
        self.exact_sections = exact_sections
        self.evidence_checks = evidence_checks or semantic is not None or rewrite_queries
        self.rewrite_queries = rewrite_queries
        self.project_planner = project_planner
        self._company_hash = hashlib.sha256(serialize(company).encode("utf-8")).hexdigest()
        manifest = json.loads((silver / "manifest.json").read_bytes())
        if manifest.get("schema_version") != "1.0.0":
            raise ValueError("Unsupported Silver manifest version")
        self._entries = {}
        for entry in manifest["records"]:
            key = (entry["document_id"], entry["version_id"])
            if key in self._entries:
                raise ValueError("Duplicate document/version entry in Silver manifest")
            self._entries[key] = entry

    def _context(self, employee_id: str, as_of: date | None) -> SearchContext:
        if not any(employee["employee_id"] == employee_id for employee in self.company["employees"]):
            raise ValueError("Unknown Meridian employee")
        return SearchContext(employee_id, as_of or date.fromisoformat(self.company["as_of_date"]), as_of is not None)

    def _load(self, entry: dict) -> dict:
        document_id = entry["document_id"]
        input_hash = entry["input_sha256"]
        checksum = entry["record_sha256"]
        if not (DOCUMENT_ID.fullmatch(document_id) and FULL_HASH.fullmatch(input_hash) and FULL_HASH.fullmatch(checksum)):
            raise ValueError("Invalid Silver manifest identifiers")
        relative = Path("records", document_id, input_hash, f"{checksum}.json")
        if relative.as_posix() != entry["path"]:
            raise ValueError("Silver path does not match the document and hashes")
        contents = (self.silver / relative).read_bytes()
        if hashlib.sha256(contents).hexdigest() != checksum:
            raise ValueError("Silver record failed integrity verification")
        record = json.loads(contents)
        for field in ("document_id", "version_id", "edition_status"):
            if record[field] != entry[field]:
                raise ValueError("Silver record does not match the manifest")
        if record["is_synthetic"] and record["source_metadata"]["provenance"]["dataset_sha256"] != self._company_hash:
            raise ValueError("Silver permissions refer to a different company snapshot. Regenerate Silver.")
        return record

    def lookup_source(self, employee_id: str, document_id: str, version_id: str,
                      *, as_of: date | None = None) -> dict | None:
        """Return a source only when its identity, audience, and date match."""
        context = self._context(employee_id, as_of)
        entry = self._entries.get((document_id, version_id))
        if entry is None:
            return None
        record = self._load(entry)
        if not _eligible(record, self.company, context):
            return None
        return {"citation": _citation(record, {}), "sections": record["sections"]}

    def search(self, employee_id: str, question: str, *, as_of: date | None = None,
               source_type: str | None = None, limit: int = 3, evidence_checks: bool = False) -> dict:
        context = self._context(employee_id, as_of)
        if len(question) > 1500 or not 1 <= limit <= 10:
            raise ValueError("Use a query of at most 1,500 characters and a limit between 1 and 10")
        if source_type is not None and source_type not in SOURCE_TYPES:
            raise ValueError("Unknown source type")
        planner = self.project_planner if source_type in (None, "internal_reference") else None
        if queries := directory_queries(question, self.company, planner):
            return self._directory_result(context, queries, source_type, limit)
        terms = _terms(question)
        if not terms or len(terms) > 24:
            return _response(context, [])
        evidence, metadata = self._search_index(
            context, terms, source_type, limit, question, evidence_checks or self.evidence_checks
        )
        result = _response(context, evidence) | metadata
        if not evidence and (message := metadata.get("missing_message")):
            result["answer"] = message
        return result

    def _directory_result(self, context: SearchContext, queries: list[DirectoryQuery],
                          source_type: str | None, limit: int) -> dict:
        sources = []
        answers = []
        for query in queries:
            if source_type not in (None, "internal_reference"):
                answers.append("Select All sources or Company references to search the directory.")
                continue
            if context.as_of < date.fromisoformat(self.company["as_of_date"]):
                answers.append(f"The directory starts at the {self.company['as_of_date']} company snapshot.")
                continue
            if len(sources) == limit:
                answers.append("The source limit was reached. Increase it or ask for the remaining directory separately.")
                break
            document_id, heading = query.source
            for key, entry in self._entries.items():
                if key[0] != document_id:
                    continue
                record = self._load(entry)
                if not _eligible(record, self.company, context) or record["knowledge_type"] != "internal_reference":
                    continue
                section = next((part for part in record["sections"] if part.get("heading") == heading), None)
                if section is None or (answer := query.render(section["text"])) is None:
                    continue
                locator = {field: section[field] for field in (*LOCATORS, "heading") if field in section}
                sources.append({"excerpt": section["text"], "citation": _citation(record, locator)})
                answers.append(answer)
                break
            else:
                answers.append("No matching directory entry is available.")
        result = _response(context, sources)
        return dict(result, answer="\n\n".join(dict.fromkeys(answers)), direct_answer=True,
                    retrieval_strategy="exact_section")

    def _search_index(self, context: SearchContext, terms: tuple[str, ...],
                      source_type: str | None, limit: int, question: str,
                      evidence_checks: bool) -> tuple[list[dict], dict]:
        # Index only eligible documents. Restricted records cannot affect rank or snippet selection.
        direct = section_query(question, source_type) if self.exact_sections else None
        explicit_section = direct is not None and bool(direct.references)
        requirement = EvidenceRequirement()
        if not explicit_section:
            requested = requirement_for(question, self.company, source_type)
            if evidence_checks or requested.is_directory or requested.missing_message:
                requirement = requested
        documents = []
        rows = []
        for entry in self._entries.values():
            record = self._load(entry)
            if not _eligible(record, self.company, context):
                continue
            if record["document_id"] in (EMPLOYEE_DIRECTORY_ID, COMPANY_DIRECTORY_ID, PROJECT_DIRECTORY_ID):
                continue
            if source_type and record["knowledge_type"] != source_type:
                continue
            if explicit_section and record["knowledge_type"] != "regulation":
                continue
            if not requirement.allows_record(record):
                continue
            number = len(documents)
            documents.append(record)
            for section_number, section in enumerate(record["sections"]):
                if not _searchable_section(record, section) or not requirement.allows_section(section):
                    continue
                if requirement.is_directory:
                    rows.append((number, section_number, record["title"], section.get("heading", ""), section["text"]))
                    continue
                for excerpt in _passages(section["text"]):
                    rows.append((number, section_number, record["title"], section.get("heading", ""), excerpt))

        if requirement.is_directory:
            return _select(range(1, len(rows) + 1), rows, documents, limit, distinct_sections=True), {
                "retrieval_strategy": "exact_section",
                "missing_message": requirement.missing_message,
            }

        if direct is not None:
            sections = matching_sections(direct, documents)
            exact_rows = [row for row in rows if row[:2] in sections]
            if exact_rows or direct.references:
                present = {sections[row[:2]] for row in exact_rows}
                missing = [reference for reference in direct.references if reference not in present]
                return _select(_exact_rank(exact_rows, terms), exact_rows, documents, limit,
                               distinct_sections=True), {
                    "retrieval_strategy": "exact_section",
                    "unmatched_section_references": missing,
                }

        ranks = _keyword_rank(rows, terms)
        rewritten = rewrite_query(question, source_type) if self.rewrite_queries and rows else None
        alternate_terms = _terms(rewritten) if rewritten is not None else ()
        applied = bool(alternate_terms and alternate_terms != terms and len(alternate_terms) <= 24)
        supplemental = _keyword_rank(rows, alternate_terms) if applied else []
        if self.semantic is not None or applied:
            semantic = self.semantic.rank(question, documents, rows) if self.semantic is not None else []
            ranks = fuse(ranks, semantic, supplemental)
        if self.reranker is not None:
            ranks = self.reranker.rank(rewritten if rewritten and supplemental else question, ranks, rows)
        metadata = {"retrieval_strategy": "ranked"}
        if requirement.missing_message:
            metadata["missing_message"] = requirement.missing_message
        if self.rewrite_queries:
            metadata["query_rewrite_applied"] = applied
        return _select(ranks, rows, documents, limit), metadata


def _exact_rank(rows: list[tuple], terms: tuple[str, ...]) -> list[int]:
    ranked = _keyword_rank(rows, terms) if rows else []
    included = set(ranked)
    ranked.extend(rowid for rowid in range(1, len(rows) + 1) if rowid not in included)
    # Avoid returning a bare repeat of the heading when the section has body text.
    return sorted(ranked, key=lambda rowid: len(rows[rowid - 1][4].split()) < 8)


def _keyword_rank(rows: list[tuple], terms: tuple[str, ...]) -> list[int]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("""CREATE VIRTUAL TABLE passages USING fts5(
            document UNINDEXED, section UNINDEXED, title, heading, excerpt,
            tokenize='porter unicode61')""")
        db.executemany("INSERT INTO passages VALUES (?, ?, ?, ?, ?)", rows)

        # Use SQLite's tokenizer for both query normalization and evidence coverage.
        db.execute("""CREATE VIRTUAL TABLE query_tokens USING fts5(
            token, tokenize='porter unicode61')""")
        db.executemany("INSERT INTO query_tokens VALUES (?)", ((term,) for term in terms))
        db.execute("CREATE VIRTUAL TABLE query_vocab USING fts5vocab(query_tokens, 'row')")
        stems = [term for (term,) in db.execute("SELECT term FROM query_vocab ORDER BY term")]
        if not stems:
            return []
        # Terms are separately quoted and bound. User input is never an FTS expression.
        hits = db.execute("""
            SELECT rowid, bm25(passages, 0, 0, 4, 2, 1) AS rank
            FROM passages WHERE passages MATCH ? ORDER BY rank, rowid LIMIT 200
        """, (" OR ".join(f'"{term}"' for term in terms),)).fetchall()
        if not hits:
            return []
        db.execute("CREATE VIRTUAL TABLE passage_vocab USING fts5vocab(passages, 'instance')")
        # Query vocabulary stems are for coverage checks only. Raw terms above avoid double stemming.
        placeholders = ", ".join("?" for _ in stems)
        candidates = {rowid for rowid, *_ in hits}
        coverage = {}
        in_excerpt = set()
        query = f"SELECT doc, term, col FROM passage_vocab WHERE term IN ({placeholders})"
        for rowid, term, column in db.execute(query, stems):
            if rowid in candidates:
                coverage.setdefault(rowid, set()).add(term)
                if column == "excerpt":
                    in_excerpt.add(rowid)
    required = min(len(stems), max(2, math.ceil(len(stems) * 0.6)))
    return [rowid for rowid, _ in hits if rowid in in_excerpt and len(coverage.get(rowid, ())) >= required]


def _select(ranks, rows, documents, limit, *, distinct_sections: bool = False):
    """Select one passage per version, or per section for exact lookups."""
    evidence = []
    used = set()
    seen_text = set()
    for rowid in ranks:
        document, section_index, _, _, excerpt = rows[rowid - 1]
        record = documents[document]
        key = (record["document_id"], record["version_id"], section_index if distinct_sections else None)
        if key in used or (not distinct_sections and excerpt in seen_text):
            continue
        section = record["sections"][section_index]
        locator = {field: section[field] for field in LOCATORS if field in section}
        if "heading" in section:
            locator["heading"] = section["heading"]
        evidence.append({"excerpt": excerpt, "citation": _citation(record, locator)})
        used.add(key)
        seen_text.add(excerpt)
        if len(evidence) == limit:
            break
    return evidence


def _response(context: SearchContext, evidence: list[dict]) -> dict:
    if evidence:
        answer = "Relevant source excerpts\n\n" + "\n\n".join(
            f"[{number}] {result['excerpt']}" for number, result in enumerate(evidence, 1)
        )
    else:
        answer = "I couldn't find enough accessible evidence to answer that question."
    return {"status": "evidence_found" if evidence else "insufficient_evidence",
            "as_of_date": context.as_of.isoformat(), "answer": answer, "sources": evidence}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?")
    parser.add_argument("--employee", required=True, help="Fictional Meridian employee ID")
    parser.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--silver", type=Path, default=Path("data/silver"))
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--source-type", choices=SOURCE_TYPES)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--mode", choices=SEARCH_MODES, default="keyword")
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIRECTORY)
    parser.add_argument("--vector-cache", type=Path, default=VECTOR_CACHE)
    parser.add_argument("--reranker-dir", type=Path, default=RERANKER_DIRECTORY)
    parser.add_argument("--no-exact-sections", action="store_true", help="Compare search without direct section lookup")
    parser.add_argument("--generate", action="store_true", help="Synthesize a cited answer using local Qwen3 by default")
    parser.add_argument("--answer-provider", choices=ANSWER_PROVIDERS, default="ollama")
    parser.add_argument("--ollama-port", type=int, default=DEFAULT_OLLAMA_PORT)
    parser.add_argument("--source", nargs=2, metavar=("DOCUMENT_ID", "VERSION_ID"),
                        help="Open a cited version under the same access and date rules")
    args = parser.parse_args()
    if (args.question is None) == (args.source is None):
        parser.error("Supply a question or --source DOCUMENT_ID VERSION_ID")
    if args.generate and args.source:
        parser.error("--generate requires a question")
    try:
        company = json.loads(args.company.read_bytes())
        semantic = SemanticRanker(args.model_dir, args.vector_cache) if args.mode != "keyword" and args.question else None
        reranker = PassageReranker(args.reranker_dir) if args.mode in ("reranked", "rewritten") and args.question else None
        service = SilverSearch(args.silver, company, semantic=semantic, reranker=reranker,
                               exact_sections=not args.no_exact_sections, evidence_checks=args.generate,
                               rewrite_queries=args.mode == "rewritten")
        if args.source:
            result = service.lookup_source(args.employee, *args.source, as_of=args.as_of)
            if result is None:
                parser.exit(1, "Source unavailable.\n")
        else:
            result = service.search(args.employee, args.question, as_of=args.as_of,
                                    source_type=args.source_type, limit=args.limit)
            if args.generate:
                from pipelines.answers.grounded import synthesize

                provider = create_answer_model(args.answer_provider, ollama_port=args.ollama_port)
                result = synthesize(args.question, result, provider)
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Error: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
