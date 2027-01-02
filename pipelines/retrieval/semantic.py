"""Rank permission-filtered passages by local embedding similarity."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

from pipelines.artifacts import write_atomically
from pipelines.retrieval.evidence import VERSION as EVIDENCE_GATE_VERSION
from pipelines.retrieval.minilm import MODEL_DIRECTORY, MiniLM

VECTOR_CACHE = Path("data/gold/minilm")
MIN_SIMILARITY = 0.43
FUSION_K = 20
REWRITE_WEIGHT = 0.5


def _hash(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class SemanticRanker:
    def __init__(self, model_dir: Path = MODEL_DIRECTORY, cache_dir: Path = VECTOR_CACHE, *, model=None):
        self.model = MiniLM(model_dir) if model is None else model
        self.cache_dir = cache_dir

    @property
    def configuration(self) -> dict:
        return {"model": self.model.identity, "minimum_cosine": MIN_SIMILARITY, "fusion_k": FUSION_K,
                "evidence_gate": EVIDENCE_GATE_VERSION}

    def _vectors(self, version: str, passages: list[str]):
        import numpy as np

        key = _hash([self.model.identity, version, passages])
        path = self.cache_dir / f"{key}.npy"
        if path.exists():
            try:
                matrix = np.load(path, allow_pickle=False)
                if self._valid(matrix, len(passages)):
                    return matrix
            except (ValueError, OSError, EOFError):
                pass
        matrix = self.model.encode(passages)
        if not self._valid(matrix, len(passages)):
            raise ValueError("MiniLM returned invalid passage vectors")
        buffer = BytesIO()
        np.save(buffer, matrix, allow_pickle=False)
        write_atomically(path, buffer.getvalue())
        return matrix

    def _valid(self, matrix, length: int) -> bool:
        import numpy as np

        return (
            matrix.shape == (length, self.model.dimension)
            and matrix.dtype == np.float32
            and bool(np.isfinite(matrix).all())
        )

    def rank(self, question: str, documents: list[dict], rows: list[tuple]) -> list[int]:
        if not rows:
            return []
        query = self.model.encode([question])
        if not self._valid(query, 1):
            raise ValueError("MiniLM returned an invalid query vector")
        by_document = defaultdict(list)
        for rowid, (document, _, title, heading, excerpt) in enumerate(rows, 1):
            context = "\n".join(dict.fromkeys(part for part in (title, heading, excerpt) if part))
            by_document[document].append((rowid, context))
        candidates = []
        for number, passages in by_document.items():
            row_ids, texts = zip(*passages)
            vectors = self._vectors(documents[number]["version_id"], list(texts))
            scores = vectors @ query[0]
            candidates.extend((rowid, float(score)) for rowid, score in zip(row_ids, scores, strict=True)
                              if score >= MIN_SIMILARITY)
        candidates.sort(key=lambda item: (-item[1], item[0]))
        return [rowid for rowid, _ in candidates[:200]]


def fuse(keyword: list[int], semantic: list[int], supplemental: Sequence[int] = ()) -> list[int]:
    """Combine keyword and embedding rankings without comparing raw scores."""
    scores = defaultdict(float)
    for weight, ranking in ((1.0, keyword), (1.0, semantic), (REWRITE_WEIGHT, supplemental)):
        for rank, rowid in enumerate(ranking, 1):
            scores[rowid] += weight / (FUSION_K + rank)
    return sorted(scores, key=lambda rowid: (-scores[rowid], rowid))
