"""Collect official source files into Bronze and verify saved snapshots."""

import argparse
import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pipelines.artifacts import write_atomically

CATALOG = Path(__file__).with_name("sources.json")
MAX_BYTES = 32 * 1024 * 1024
MEDIA_TYPES = {"pdf": {"application/pdf"}, "html": {"text/html", "application/xhtml+xml"}}


def _https_host(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Expected a public HTTPS URL: {url}")
    return parsed.hostname


def load_catalog() -> list[dict]:
    sources = json.loads(CATALOG.read_text(encoding="utf-8"))
    ids = set()
    for source in sources:
        source_id = source["source_id"]
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", source_id) or source_id in ids:
            raise ValueError(f"Invalid or duplicate source identifier: {source_id}")
        ids.add(source_id)
        _https_host(source["source_url"])
        _https_host(source["download_url"])
        if source["format"] not in MEDIA_TYPES:
            raise ValueError(f"Unsupported format for {source_id}")
        if source["knowledge_type"] not in {"regulation", "guidance", "vendor_documentation"}:
            raise ValueError(f"Unknown knowledge type for {source_id}")
        if source["publication_date"] is not None:
            date.fromisoformat(source["publication_date"])
    if not ids:
        raise ValueError("The external source catalog is empty")
    return sources


def _check_payload(kind: str, media_type: str, contents: bytes) -> None:
    if media_type not in MEDIA_TYPES[kind] or not 0 < len(contents) <= MAX_BYTES:
        raise ValueError(f"Unexpected media type or size for {kind}: {media_type}, {len(contents)} bytes")
    if kind == "pdf" and (not contents.startswith(b"%PDF-") or b"%%EOF" not in contents[-1024:]):
        raise ValueError("Response is not a complete PDF")
    if kind == "html" and not re.search(rb"(?i)<(?:html\b|!doctype\s+html\b)", contents[:4096]):
        raise ValueError("Response lacks an HTML document header")
    if kind == "html" and b"awswaf" in contents[:16384].lower():
        raise ValueError("Received an access challenge instead of the source document")


def _download(source: dict) -> tuple[bytes, str, str]:
    approved_hosts = {_https_host(source["source_url"]), _https_host(source["download_url"])}

    class PublisherRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if _https_host(newurl) not in approved_hosts:
                raise ValueError(f"Unexpected publisher redirect: {newurl}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    request = Request(source["download_url"], headers={"User-Agent": "NexusAI-Bronze/1.0", "Accept-Encoding": "identity"})
    with build_opener(PublisherRedirect()).open(request, timeout=30) as response:
        if response.status != 200:
            raise ValueError(f"Unexpected HTTP status: {response.status}")
        contents = response.read(MAX_BYTES + 1)
        media_type = response.headers.get_content_type()
        declared_size = response.headers.get("Content-Length")
        if declared_size is not None and int(declared_size) != len(contents):
            raise ValueError("Response length does not match Content-Length")
        _check_payload(source["format"], media_type, contents)
        return contents, media_type, response.geturl()


def _verify_entry(output: Path, source: dict, entry: dict) -> None:
    if any(entry.get(key) != value for key, value in source.items()):
        raise ValueError("Saved source metadata differs from the catalog")
    if entry.get("is_synthetic") is not False:
        raise ValueError("External source must be labeled authentic")
    timestamp = datetime.fromisoformat(entry["retrieved_at"])
    if timestamp.utcoffset() != timezone.utc.utcoffset(timestamp):
        raise ValueError("Retrieval timestamp must be UTC")
    if _https_host(entry["resolved_url"]) not in {_https_host(source["source_url"]), _https_host(source["download_url"])}:
        raise ValueError("Resolved URL does not belong to the configured publisher")
    digest = entry["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid SHA-256")
    relative = f'{source["source_id"]}/{digest}/original.{source["format"]}'
    if entry["path"] != relative:
        raise ValueError("Manifest path does not match the source and hash")
    original = output / relative
    if original.stat().st_size != entry["size_bytes"] or original.stat().st_size > MAX_BYTES:
        raise ValueError("Saved original has an unexpected size")
    contents = original.read_bytes()
    if hashlib.sha256(contents).hexdigest() != digest:
        raise ValueError("Saved original does not match manifest checksum")
    _check_payload(source["format"], entry["media_type"], contents)


def collect(output: Path, *, validate: bool = False, refresh: bool = False) -> int:
    catalog = load_catalog()
    target = output / "manifest.json"
    saved = {}
    if target.exists() and not refresh:
        previous = json.loads(target.read_text(encoding="utf-8"))
        if previous["schema_version"] != "1.0.0":
            raise ValueError("Unsupported manifest version")
        saved = {entry["source_id"]: entry for entry in previous["sources"]}
        catalog_ids = {source["source_id"] for source in catalog}
        if len(saved) != len(previous["sources"]) or not saved.keys() <= catalog_ids:
            raise ValueError("Manifest has duplicate or retired sources. Use --refresh after a catalog removal.")
        if validate and saved.keys() != catalog_ids:
            raise ValueError("Manifest is missing catalog sources. Collect the new sources first.")
    if validate and not saved:
        raise ValueError("Missing manifest. Collect the external sources first.")

    entries = []
    for source in catalog:
        source_id = source["source_id"]
        try:
            entry = saved.get(source_id)
            if entry is None:
                contents, media_type, resolved_url = _download(source)
                digest = hashlib.sha256(contents).hexdigest()
                relative = f'{source_id}/{digest}/original.{source["format"]}'
                original = output / relative
                if not original.exists():
                    write_atomically(original, contents)
                entry = dict(source, is_synthetic=False, sha256=digest, path=relative,
                             size_bytes=len(contents), media_type=media_type, resolved_url=resolved_url,
                             retrieved_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            _verify_entry(output, source, entry)
        except (ValueError, OSError, KeyError) as error:
            raise ValueError(f"{source_id}: {error}") from error
        entries.append(entry)
    if len(saved) != len(entries):
        manifest = {"schema_version": "1.0.0", "sources": entries}
        write_atomically(target, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return len(entries)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/bronze/external"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--validate", action="store_true", help="Verify stored originals offline")
    mode.add_argument("--refresh", action="store_true", help="Download new snapshots and retain older originals")
    args = parser.parse_args()
    try:
        count = collect(args.output, validate=args.validate, refresh=args.refresh)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Error: {error}\n")
    print(f"Verified {count} external originals in {args.output}")


if __name__ == "__main__":
    main()
