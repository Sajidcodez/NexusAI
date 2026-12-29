"""Rerank authorized search passages locally with an MS MARCO CrossEncoder."""

import argparse
from collections import Counter
from math import isfinite
from pathlib import Path

from pipelines.retrieval.onnx import OnnxTextModel, download_files, verify_files

MODEL_ID = "cross-encoder/ms-marco-MiniLM-L6-v2"
REVISION = "7e04a311ff05454833e7ff491d0f33c461c7e181"
RERANKER_DIRECTORY = Path("data/models/ms-marco-MiniLM-L6-v2")
CANDIDATE_LIMIT = 40
PASSAGES_PER_DOCUMENT = 6
MAX_LENGTH = 256
SETUP_MODULE = "pipelines.retrieval.rerank"
FILES = {
    "onnx/model.onnx": ("model.onnx", "5d3e70fd0c9ff14b9b5169a51e957b7a9c74897afd0a35ce4bd318150c1d4d4a"),
    "tokenizer.json": ("tokenizer.json", "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"),
}


class CrossEncoder:
    identity = f"{MODEL_ID}@{REVISION}:pair-logits-256-v1"

    def __init__(self, directory: Path = RERANKER_DIRECTORY):
        verify_files(directory, FILES, SETUP_MODULE)
        self._model = OnnxTextModel(directory, max_length=MAX_LENGTH)

    def score(self, question: str, passages: list[str]) -> list[float]:
        scores = []
        for offset in range(0, len(passages), 16):
            pairs = [(question, passage) for passage in passages[offset:offset + 16]]
            logits, _ = self._model.run(pairs, "logits")
            if logits.shape != (len(pairs), 1):
                raise ValueError("CrossEncoder returned an unexpected score shape")
            scores.extend(float(score) for score in logits[:, 0])
        return scores


class PassageReranker:
    def __init__(self, model_dir: Path = RERANKER_DIRECTORY, *, model=None):
        self.model = CrossEncoder(model_dir) if model is None else model

    @property
    def configuration(self) -> dict:
        return {"model": self.model.identity, "candidate_limit": CANDIDATE_LIMIT,
                "passages_per_document": PASSAGES_PER_DOCUMENT}

    def rank(self, question: str, ranks: list[int], rows: list[tuple]) -> list[int]:
        """Score a bounded shortlist and retain hybrid order for unscored candidates."""
        candidates = []
        texts = []
        per_document = Counter()
        for rowid in ranks:
            document, _, title, heading, excerpt = rows[rowid - 1]
            if per_document[document] >= PASSAGES_PER_DOCUMENT:
                continue
            per_document[document] += 1
            candidates.append(rowid)
            texts.append("\n".join(dict.fromkeys(part for part in (title, heading, excerpt) if part)))
            if len(candidates) == CANDIDATE_LIMIT:
                break
        if not candidates:
            return []
        scores = self.model.score(question, texts)
        if len(scores) != len(candidates) or not all(isfinite(score) for score in scores):
            raise ValueError("CrossEncoder returned invalid passage scores")
        # Python's sort is stable, so tied scores preserve the hybrid order.
        reranked = [rowid for rowid, _ in sorted(zip(candidates, scores, strict=True), key=lambda item: -item[1])]
        scored = set(candidates)
        return reranked + [rowid for rowid in ranks if rowid not in scored]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reranker-dir", type=Path, default=RERANKER_DIRECTORY)
    args = parser.parse_args()
    try:
        download_files(args.reranker_dir, MODEL_ID, REVISION, FILES, SETUP_MODULE)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Error: {error}\n")
    print(f"Prepared {MODEL_ID} in {args.reranker_dir}")


if __name__ == "__main__":
    main()
