"""Normalize the published internal and external Bronze manifests into Silver."""

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from pipelines.artifacts import write_atomically
from pipelines.external.collect import collect
from pipelines.ingestion.parsers import parse, parser_identity
from pipelines.synthetic.documents import validate_directory


@dataclass(frozen=True)
class Source:
    document_id: str
    version_id: str
    edition_status: str
    format: str
    root: Path
    relative_path: str
    source_sha256: str
    metadata: dict


def _read_json(path: Path):
    return json.loads(path.read_bytes())


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bronze_sources(bronze: Path, company: Path) -> list[Source]:
    synthetic = bronze / "synthetic"
    internal_manifest = validate_directory(_read_json(company), synthetic)
    sources = []
    versions = internal_manifest["document_versions"] + internal_manifest.get("historical_versions", [])
    for entry in versions:
        version_id = entry["version_id"]
        metadata = _read_json(synthetic / version_id / "metadata.json")
        edition_status = "historical" if metadata["status"] == "superseded" else "current"
        sources.append(Source(entry["document_id"], version_id, edition_status, "md", synthetic,
                              f"{version_id}/content.md", metadata["content_sha256"], metadata))
    external = bronze / "external"
    collect(external, validate=True)
    for entry in _read_json(external / "manifest.json")["sources"]:
        # Current means selected in Bronze, including deliberately dated publications.
        sources.append(Source(entry["source_id"], entry["sha256"], "current", entry["format"], external,
                              entry["path"], entry["sha256"], entry))
    return sources


def _record_header(source: Source) -> dict:
    metadata = source.metadata
    access = metadata.get("access", {"audience": "public", "role_ids": [], "department_ids": [], "employee_ids": []})
    return {
        "schema_version": "1.0.0",
        "document_id": source.document_id,
        "version_id": source.version_id,
        "edition_status": source.edition_status,
        "title": metadata["title"],
        "knowledge_type": metadata["knowledge_type"],
        "is_synthetic": metadata["is_synthetic"],
        "confidentiality": metadata.get("confidentiality", "public"),
        "access": access,
        "bronze": {
            "collection": source.root.name,
            "path": source.relative_path,
            "format": source.format,
            "sha256": source.source_sha256,
        },
        "source_metadata": metadata,
        "parser": parser_identity(source.format),
    }


def _normalize(source: Source, header: dict) -> dict:
    contents = (source.root / source.relative_path).read_bytes()
    if _sha256(contents) != source.source_sha256:
        raise ValueError("Original changed after Bronze validation")
    sections = parse(source.format, contents)
    text = "\n\n".join(section["text"] for section in sections if section["text"])
    comparable_text = re.sub(r"\s+", " ", text).strip()
    return dict(header, sections=sections, normalized_text_sha256=_sha256(comparable_text.encode("utf-8")))


def _record_path(output: Path, header: dict, input_hash: str, checksum: str) -> Path:
    return output / "records" / header["document_id"] / input_hash / f"{checksum}.json"


def _read_cache(output: Path, header: dict, input_hash: str, previous: dict) -> dict | None:
    if not previous or previous["input_sha256"] != input_hash:
        return None
    checksum = previous["record_sha256"]
    if not re.fullmatch("[a-f0-9]{64}", checksum):
        return None
    path = _record_path(output, header, input_hash, checksum)
    if not path.is_file():
        return None
    contents = path.read_bytes()
    if _sha256(contents) != checksum:
        return None
    record = json.loads(contents)
    if any(record.get(key) != value for key, value in header.items()):
        return None
    return record


def ingest(bronze: Path, company: Path, output: Path, *, validate: bool = False) -> dict:
    """Publish only when every Bronze input has a valid Silver record."""
    sources = _bronze_sources(bronze, company)
    target = output / "manifest.json"
    prior = _read_json(target) if target.exists() else None
    if validate and prior is None:
        raise ValueError("No Silver manifest. Run ingestion first.")
    previous = {(entry["document_id"], entry["version_id"]): entry
                for entry in prior["records"]} if prior else {}
    found = set()
    entries = []
    by_text = {}
    parsed = reused = 0
    for source in sources:
        key = (source.document_id, source.version_id)
        if key in found:
            raise ValueError(f"Duplicate Bronze version identifier for {source.document_id}")
        found.add(key)
        try:
            header = _record_header(source)
            fingerprint = _sha256(_json_bytes(header))
            record = _read_cache(output, header, fingerprint, previous.get(key, {}))
            if record is None:
                if validate:
                    raise ValueError("Silver record is missing, stale, or damaged")
                record = _normalize(source, header)
                parsed += 1
            else:
                reused += 1
            contents = _json_bytes(record)
            checksum = _sha256(contents)
            path = _record_path(output, header, fingerprint, checksum)
            if not validate and (not path.exists() or path.read_bytes() != contents):
                write_atomically(path, contents)
            entries.append({
                "document_id": source.document_id,
                "version_id": source.version_id,
                "edition_status": source.edition_status,
                "input_sha256": fingerprint,
                "record_sha256": checksum,
                "path": path.relative_to(output).as_posix(),
            })
            by_text.setdefault(record["normalized_text_sha256"], []).append(
                {"document_id": source.document_id, "version_id": source.version_id}
            )
        except Exception as error:
            raise ValueError(f"{source.document_id} ({source.version_id}): {error}") from error

    manifest = {
        "schema_version": "1.0.0",
        "records": entries,
        # Flag duplicates without merging provenance or granting access across records.
        "duplicate_content": [{"normalized_text_sha256": key, "versions": versions}
                              for key, versions in sorted(by_text.items()) if len(versions) > 1],
    }
    if validate and manifest != prior:
        raise ValueError("Silver manifest differs from the validated records")
    if not validate and manifest != prior:
        write_atomically(target, _json_bytes(manifest))
    return {"records": len(entries), "parsed": parsed, "reused": reused,
            "duplicate_groups": len(manifest["duplicate_content"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bronze", type=Path, default=Path("data/bronze"))
    parser.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--output", type=Path, default=Path("data/silver"))
    parser.add_argument("--validate", action="store_true", help="Check existing Silver records without writing")
    args = parser.parse_args()
    try:
        result = ingest(args.bronze, args.company, args.output, validate=args.validate)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f"Error: {error}\n")
    action = "Verified" if args.validate else "Processed"
    print(f"{action} {result['records']} Silver records "
          f"({result['parsed']} parsed, {result['reused']} reused, {result['duplicate_groups']} duplicate groups).")


if __name__ == "__main__":
    main()
