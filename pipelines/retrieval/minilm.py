"""Download pinned MiniLM files and run sentence embeddings locally."""

import argparse
from pathlib import Path

from pipelines.retrieval.onnx import OnnxTextModel, download_files, verify_files

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
MODEL_DIRECTORY = Path("data/models/all-MiniLM-L6-v2")
DIMENSION = 384
MAX_LENGTH = 256
FILES = {
    "onnx/model.onnx": ("model.onnx", "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"),
    "tokenizer.json": ("tokenizer.json", "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"),
}


def download_model(directory: Path) -> None:
    download_files(directory, MODEL_ID, REVISION, FILES, "pipelines.retrieval.minilm")


class MiniLM:
    dimension = DIMENSION

    def __init__(self, directory: Path = MODEL_DIRECTORY):
        verify_files(directory, FILES, "pipelines.retrieval.minilm")
        self._model = OnnxTextModel(directory, max_length=MAX_LENGTH)
        self.identity = f"{MODEL_ID}@{REVISION}:mean-l2-256-v1"

    def encode(self, texts: list[str]):
        """Mean-pool unpadded token embeddings and L2-normalize for cosine search."""
        np = self._model.np
        vectors = np.empty((len(texts), self.dimension), dtype=np.float32)
        lengths = sorted(range(len(texts)), key=lambda index: len(texts[index]))
        for offset in range(0, len(lengths), 32):
            indices = lengths[offset:offset + 32]
            hidden, attention = self._model.run([texts[index] for index in indices], "last_hidden_state")
            mask = attention[:, :, None].astype(np.float32)
            pooled = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            vectors[indices] = pooled / np.maximum(norms, 1e-12)
        return vectors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIRECTORY)
    args = parser.parse_args()
    try:
        download_model(args.model_dir)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Error: {error}\n")
    print(f"Prepared {MODEL_ID} in {args.model_dir}")


if __name__ == "__main__":
    main()
