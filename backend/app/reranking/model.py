from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import version
from math import isfinite
from pathlib import Path
from time import perf_counter

from tokenizers import Tokenizer

from app.embedding.assets import ModelUnavailable, verified
from app.embedding.profile import TOKENIZERS_VERSION
from app.reranking.assets import ASSETS, SEQUENCE_LIMIT, WINDOW_OVERLAP


class RerankingLimit(ValueError):
    pass


class RerankingStopped(RuntimeError):
    pass


@dataclass(frozen=True)
class Limits:
    batch_size: int
    candidates: int
    windows: int
    pairs: int


@dataclass(frozen=True)
class Score:
    logit: float
    input_tokens: int
    windows: int


@dataclass(frozen=True)
class ScoredBatch:
    scores: list[Score]
    model_load_ms: float
    inference_ms: float

    @property
    def pair_count(self) -> int:
        return sum(score.windows for score in self.scores)


def passage_windows(tokens: list[int], budget: int, max_windows: int) -> list[list[int]]:
    if budget < 1:
        raise RerankingLimit("The query leaves no room for passage tokens.")
    if len(tokens) <= budget:
        return [tokens]
    stride = budget - min(WINDOW_OVERLAP, budget // 2)
    additional = (len(tokens) - budget + stride - 1) // stride
    if additional + 1 > max_windows:
        raise RerankingLimit("A passage exceeds the reranker window limit.")
    return [tokens[start : start + budget] for start in range(0, (additional + 1) * stride, stride)]


class LocalReranker:
    def __init__(self, path: Path, threads: int):
        self.path = path
        self.threads = threads

    @cached_property
    def tokenizer(self) -> Tokenizer:
        if version("tokenizers") != TOKENIZERS_VERSION:
            raise ModelUnavailable("The reranker tokenizer runtime is incompatible.")
        tokenizer = Tokenizer.from_file(str(verified(self.path, "tokenizer.json", ASSETS)))
        tokenizer.no_padding()
        tokenizer.no_truncation()
        query = tokenizer.encode("sample query", add_special_tokens=False).ids
        passage = tokenizer.encode("sample passage", add_special_tokens=False).ids
        if tokenizer.encode("sample query", "sample passage").ids != self.pair(query, passage):
            raise ModelUnavailable("The reranker pair format is incompatible.")
        return tokenizer

    @staticmethod
    def pair(query: Sequence[int], passage: Sequence[int]) -> list[int]:
        # Verified against the native pair post-processor when loading the tokenizer.
        return [0, *query, 2, 2, *passage, 2]

    @cached_property
    def model(self):
        for name in ("config.json", "model.safetensors"):
            verified(self.path, name, ASSETS)
        try:
            import torch
            from transformers import XLMRobertaForSequenceClassification

            if version("transformers") != "5.27.1" or torch.__version__.split("+")[0] != "2.16.0":
                raise ModelUnavailable("The reranker runtime is incompatible.")
            torch.set_num_threads(self.threads)
            model = XLMRobertaForSequenceClassification.from_pretrained(
                self.path, local_files_only=True, use_safetensors=True
            ).eval()
            if (
                model.config.num_labels != 1
                or model.config.pad_token_id != 1
                or model.config.max_position_embeddings != SEQUENCE_LIMIT + 2
            ):
                raise ModelUnavailable("The reranker model configuration is incompatible.")
            return model
        except (OSError, ValueError, ImportError):
            raise ModelUnavailable("Install the pinned reranker runtime and assets.") from None

    def score_batch(self, pairs: list[list[int]]) -> list[float]:
        import torch

        model = self.model
        width = max(map(len, pairs))
        ids = torch.tensor([pair + [1] * (width - len(pair)) for pair in pairs])
        mask = torch.tensor([[1] * len(pair) + [0] * (width - len(pair)) for pair in pairs])
        with torch.inference_mode():
            return model(input_ids=ids, attention_mask=mask).logits[:, 0].tolist()

    def score(
        self,
        question: str,
        passages: Sequence[str],
        limits: Limits,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> ScoredBatch:
        if len(passages) > limits.candidates:
            raise RerankingLimit("Too many candidates to rerank.")
        if not passages:
            return ScoredBatch([], 0.0, 0.0)
        if cancelled():
            raise RerankingStopped
        started = perf_counter()
        tokenizer_loaded = "tokenizer" in self.__dict__
        tokenizer = self.tokenizer
        load_ms = 0.0 if tokenizer_loaded else (perf_counter() - started) * 1000
        query = tokenizer.encode(question, add_special_tokens=False).ids
        budget = SEQUENCE_LIMIT - len(query) - tokenizer.num_special_tokens_to_add(True)
        pairs = []
        sizes = []
        for passage in passages:
            if cancelled():
                raise RerankingStopped
            tokens = tokenizer.encode(passage, add_special_tokens=False).ids
            windows = passage_windows(tokens, budget, limits.windows)
            if len(pairs) + len(windows) > limits.pairs:
                raise RerankingLimit("Too many query-passage windows to rerank.")
            pairs.extend(self.pair(query, window) for window in windows)
            sizes.append(len(windows))
        if cancelled():
            raise RerankingStopped
        if "model" not in self.__dict__:
            load_start = perf_counter()
            _ = self.model
            load_ms += (perf_counter() - load_start) * 1000
        start_inference = perf_counter()
        logits = []
        for start in range(0, len(pairs), limits.batch_size):
            if cancelled():
                raise RerankingStopped
            batch = pairs[start : start + limits.batch_size]
            results = self.score_batch(batch)
            if len(results) != len(batch) or not all(isfinite(value) for value in results):
                raise ValueError("The reranker returned invalid scores.")
            logits.extend(results)
        scores = []
        start = 0
        for size in sizes:
            end = start + size
            scores.append(Score(max(logits[start:end]), max(map(len, pairs[start:end])), size))
            start = end
        return ScoredBatch(
            scores, round(load_ms, 2), round((perf_counter() - start_inference) * 1000, 2)
        )
