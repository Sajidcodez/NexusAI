import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipelines.external.collect import collect, load_catalog


def fixture_download(source):
    if source["format"] == "pdf":
        contents = f'%PDF-1.7\n{source["source_id"]}\n%%EOF'.encode()
        media_type = "application/pdf"
    else:
        contents = f'<html><title>{source["source_id"]}</title></html>'.encode()
        media_type = "text/html"
    return contents, media_type, source["download_url"]


class ExternalCollectionTests(unittest.TestCase):
    def test_offline_validation_and_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with patch("pipelines.external.collect._download", side_effect=fixture_download):
                self.assertEqual(collect(output), 15)
            with patch("pipelines.external.collect._download", side_effect=AssertionError("Unexpected network")):
                self.assertEqual(collect(output, validate=True), 15)
            manifest = json.loads((output / "manifest.json").read_text())
            source = manifest["sources"][0]
            original = output / source["path"]
            original.write_bytes(original.read_bytes().replace(b"PDF-1.7", b"PDF-1.6"))
            with self.assertRaisesRegex(ValueError, "checksum"):
                collect(output, validate=True)

    def test_failed_refresh_preserves_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with patch("pipelines.external.collect._download", side_effect=fixture_download):
                collect(output)
            manifest = output / "manifest.json"
            before = manifest.read_bytes()
            with patch("pipelines.external.collect._download", side_effect=OSError("publisher unavailable")):
                with self.assertRaisesRegex(ValueError, "publisher unavailable"):
                    collect(output, refresh=True)
            self.assertEqual(manifest.read_bytes(), before)

    def test_catalog_expansion_downloads_only_new_sources(self):
        sources = load_catalog()
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with patch("pipelines.external.collect.load_catalog", return_value=sources[:10]):
                with patch("pipelines.external.collect._download", side_effect=fixture_download):
                    self.assertEqual(collect(output), 10)
            with self.assertRaisesRegex(ValueError, "missing catalog sources"):
                collect(output, validate=True)
            with patch("pipelines.external.collect._download", side_effect=fixture_download) as download:
                self.assertEqual(collect(output), 15)
                self.assertEqual([call.args[0] for call in download.call_args_list], sources[10:])

    def test_catalog_contains_distinct_external_source_types(self):
        sources = load_catalog()
        self.assertEqual(len({entry["source_id"] for entry in sources}), 15)
        self.assertEqual(
            {entry["knowledge_type"] for entry in sources},
            {"regulation", "guidance", "vendor_documentation"},
        )
