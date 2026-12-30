from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib.metadata import version
from math import hypot, isfinite
from pathlib import Path
from time import perf_counter
from typing import Protocol

from tokenizers import Tokenizer

from app.embedding.assets import ModelUnavailable, verified
from app.embedding.profile import BGE, DIMENSIONS, INPUT_LIMIT, TOKENIZERS_VERSION, Profile


class InvalidVector(ValueError):
    pass


class InputTooLong(ValueError):
    pass


def unit_vector(values: Sequence[float]) -> list[float]:
    if len(values) != DIMENSIONS or not all(isfinite(value) for value in values):
        raise InvalidVector("The embedding has invalid dimensions or numeric values.")
    norm = hypot(*values)
    if not isfinite(norm) or norm == 0:
        raise InvalidVector("The embedding has an invalid norm.")
    converted = array("f", (value / norm for value in values))
    if abs(hypot(*converted) - 1) > 1e-5:
        raise InvalidVector("The embedding could not be normalized.")
    return converted.tolist()


@lru_cache(maxsize=4)
def native_tokenizer(path: Path) -> Tokenizer:
    if version("tokenizers") != TOKENIZERS_VERSION:
        raise ModelUnavailable("The installed model tokenizer is incompatible.")
    result = Tokenizer.from_file(str(verified(path, "tokenizer.json")))
    result.no_truncation()
    result.no_padding()
    if result.num_special_tokens_to_add(False) != 2:
        raise ModelUnavailable("The model tokenizer has unexpected special tokens.")
    return result


@dataclass(frozen=True)
class EmbeddingResult:
    vector: list[float]
    input_token_count: int
    model_identifier: str = BGE.model
    model_revision: str = BGE.revision


class EmbeddingProvider(Protocol):
    def get_profile(self) -> Profile: ...
    def count_input_tokens(self, text: str) -> int: ...
    def embed_documents(self, texts: Sequence[str]) -> list[EmbeddingResult]: ...
    def embed_query(self, text: str) -> EmbeddingResult: ...


class LocalBGEEmbeddingProvider:
    def __init__(self, path: Path, threads: int = 2) -> None:
        self.path = path
        self.threads = threads
        self.model = None
        self.load_ms = 0.0

    def get_profile(self) -> Profile:
        return BGE

    def count_input_tokens(self, text: str) -> int:
        return len(native_tokenizer(self.path).encode(text).ids)

    def _load(self):
        start = perf_counter()
        for name in ("config.json", "model.safetensors"):
            verified(self.path, name)
        try:
            import torch
            from transformers import BertModel

            if version("transformers") != "5.27.1" or torch.__version__.split("+")[0] != "2.16.0":
                raise ModelUnavailable("The installed model runtime is incompatible.")
            torch.set_num_threads(self.threads)
            model = BertModel.from_pretrained(
                self.path, local_files_only=True, use_safetensors=True
            ).to(device="cpu", dtype=torch.float32)
            if (model.config.hidden_size, model.config.max_position_embeddings) != (
                DIMENSIONS,
                INPUT_LIMIT,
            ):
                raise ModelUnavailable("The local model configuration is incompatible.")
            self.model = model.eval()
        except (ImportError, OSError, ValueError):
            raise ModelUnavailable(
                "Install the pinned embedding runtime and model assets."
            ) from None
        self.load_ms = (perf_counter() - start) * 1000
        return self.model

    def embed_documents(self, texts: Sequence[str]) -> list[EmbeddingResult]:
        if not texts:
            return []
        tokenizer = native_tokenizer(self.path)
        inputs = tokenizer.encode_batch(list(texts))
        lengths = [len(item.ids) for item in inputs]
        if max(lengths) > INPUT_LIMIT or any(item.overflowing for item in inputs):
            raise InputTooLong("The model input exceeds its 512-token sequence limit.")
        model = self.model if self.model is not None else self._load()
        import torch

        width = max(lengths)
        ids = torch.tensor([item.ids + [0] * (width - len(item.ids)) for item in inputs])
        mask = torch.tensor([[1] * n + [0] * (width - n) for n in lengths])
        with torch.inference_mode():
            vectors = model(input_ids=ids, attention_mask=mask).last_hidden_state[:, 0].tolist()
        return [
            EmbeddingResult(unit_vector(vector), length)
            for vector, length in zip(vectors, lengths, strict=True)
        ]

    def embed_query(self, text: str) -> EmbeddingResult:
        return self.embed_documents([BGE.query_prefix + text])[0]


@lru_cache(maxsize=2)
def provider(path: Path, threads: int) -> LocalBGEEmbeddingProvider:
    return LocalBGEEmbeddingProvider(path, threads)
