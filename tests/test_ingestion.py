import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipelines.ingestion.parsers import parse
from pipelines.ingestion.silver import Source, ingest


class IngestionTests(unittest.TestCase):
    def test_markdown_keeps_locations_and_fenced_content(self):
        sections = parse("md", b"# Policy\n\n```text\n# Example\n```\n\n## Decision\n\nHold.\n")
        self.assertEqual([section["heading"] for section in sections], ["Policy", "Decision"])
        self.assertIn("# Example", sections[0]["text"])
        self.assertEqual(sections[1]["start_line"], 7)

    def test_html_extracts_article_after_separate_title(self):
        sections = parse("html", b"""
            <html><body><main>
            <div class="content"><h1 id="title">Title</h1></div>
            <div class="content"><p>Intro.</p><h2 id="scope">Scope</h2>
            <p>This <strong>body</strong> matters.</p><script>ignore this</script>
            </div></main></body></html>""")
        self.assertIn("Intro.", sections[0]["text"])
        self.assertEqual(sections[1]["anchor"], "scope")
        self.assertIn("This body matters.", sections[1]["text"])
        self.assertNotIn("ignore this", sections[1]["text"])

    def test_cfr_section_reference_survives_extraction(self):
        sections = parse("html", """
            <html><body><span class="CFRGRANULE"><span class="SECTION">
            <span class="SECTNO">§ 164.302</span><span class="SUBJECT">Applicability.</span>
            <span class="P">First rule.</span><span class="P">Second rule.</span>
            </span></span></body></html>""".encode())
        self.assertEqual(sections[0]["section_reference"], "§ 164.302")
        self.assertIn("§ 164.302 Applicability.\n\nFirst rule.\n\nSecond rule.", sections[0]["text"])

    def test_duplicates_keep_distinct_permissions_and_reuse_intact_records(self):
        from hashlib import sha256

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "synthetic"
            root.mkdir()
            contents = b"# Shared text\n\nSame body.\n"
            (root / "content.md").write_bytes(contents)
            digest = sha256(contents).hexdigest()
            assets = []
            for number, audience in enumerate(("all_employees", "restricted"), 1):
                assets.append(Source(f"doc_{number:03}", f"version_{number}", "current", "md", root,
                                     "content.md", digest, {
                                         "title": "Shared text", "confidentiality": "internal",
                                         "is_synthetic": True, "knowledge_type": "internal_record",
                                         "access": {"audience": audience},
                                     }))
            output = base / "silver"
            with patch("pipelines.ingestion.silver._bronze_sources", return_value=assets):
                first = ingest(base, base / "company.json", output)
                self.assertEqual((first["parsed"], first["duplicate_groups"]), (2, 1))
                manifest = json.loads((output / "manifest.json").read_text())
                files = [output / entry["path"] for entry in manifest["records"]]
                readers = [json.loads(path.read_text())["access"]["audience"] for path in files]
                self.assertEqual(readers, ["all_employees", "restricted"])
                self.assertEqual(ingest(base, base / "company.json", output, validate=True)["reused"], 2)
                files[1].write_text("{}")
                with self.assertRaisesRegex(ValueError, "damaged"):
                    ingest(base, base / "company.json", output, validate=True)
                repaired = ingest(base, base / "company.json", output)
                self.assertEqual((repaired["parsed"], repaired["reused"]), (1, 1))
