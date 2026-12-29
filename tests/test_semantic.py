import importlib.util
import tempfile
import unittest
from pathlib import Path

from pipelines.retrieval.semantic import SemanticRanker, fuse


class SemanticTests(unittest.TestCase):
    def test_fusion_promotes_passage_supported_by_both_rankings(self):
        self.assertEqual(fuse([4, 2], [7, 2]), [2, 4, 7])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "semantic dependencies are optional")
    def test_semantic_threshold_and_cache(self):
        import numpy as np

        class FakeModel:
            identity = "fixture-embeddings-v1"
            dimension = 2
            calls = []

            def encode(self, texts):
                self.calls.append(texts)
                return np.asarray([[1, 0] if "match" in text else [0, 1] for text in texts], dtype=np.float32)

        with tempfile.TemporaryDirectory() as directory:
            model = FakeModel()
            ranker = SemanticRanker(cache_dir=Path(directory), model=model)
            documents = [{"version_id": "original"}]
            rows = [(0, 0, "Title", "", "match"), (0, 1, "Title", "", "different")]
            self.assertEqual(ranker.rank("match", documents, rows), [1])
            self.assertEqual(ranker.rank("match", documents, rows), [1])
            self.assertEqual(len(model.calls), 3)
            self.assertEqual(sum(len(batch) == 2 for batch in model.calls), 1)
            self.assertEqual(ranker.rank("match", [{"version_id": "updated"}], rows), [1])
            self.assertEqual(sum(len(batch) == 2 for batch in model.calls), 2)
