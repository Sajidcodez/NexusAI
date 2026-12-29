"""Shared download verification and CPU inference for pinned model files."""

import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

from pipelines.artifacts import write_atomically


def verify_files(directory: Path, files: dict, setup_module: str) -> None:
    for filename, digest in files.values():
        path = directory / filename
        if not path.is_file():
            raise ValueError(f"Missing {path}. Run python -m {setup_module} first.")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Model file checksum mismatch: {path}")


def download_files(directory: Path, model_id: str, revision: str, files: dict, setup_module: str) -> None:
    for source, (filename, digest) in files.items():
        path = directory / filename
        if path.exists():
            continue
        url = f"https://huggingface.co/{model_id}/resolve/{revision}/{source}"
        with urlopen(url, timeout=60) as response:
            if response.status != 200 or not response.geturl().startswith("https://"):
                raise ValueError(f"Unexpected response downloading {source}")
            maximum_bytes = 100 * 1024 * 1024
            data = response.read(maximum_bytes + 1)
        if not 0 < len(data) <= maximum_bytes:
            raise ValueError(f"Unexpected download size: {filename}")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Model download checksum mismatch: {filename}")
        write_atomically(path, data)
    verify_files(directory, files, setup_module)


class OnnxTextModel:
    def __init__(self, directory: Path, *, max_length: int):
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ModuleNotFoundError as error:
            raise ValueError("Install local model dependencies with pip install -e '.[semantic]'") from error
        self.np = np
        ort.disable_telemetry_events()
        self._tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=max_length)
        self._tokenizer.enable_padding(pad_id=self._tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(directory / "model.onnx"), options,
                                             providers=["CPUExecutionProvider"])
        self._input_names = {item.name for item in self._session.get_inputs()}

    def run(self, texts: list[str] | list[tuple[str, str]], output_name: str):
        np = self.np
        tokens = self._tokenizer.encode_batch(texts)
        attention = np.asarray([token.attention_mask for token in tokens], dtype=np.int64)
        feeds = {
            "input_ids": np.asarray([token.ids for token in tokens], dtype=np.int64),
            "attention_mask": attention,
        }
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.asarray([token.type_ids for token in tokens], dtype=np.int64)
        result = self._session.run([output_name], feeds)[0]
        return result, attention
