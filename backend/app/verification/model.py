import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property
from importlib.metadata import version
from math import isclose, isfinite
from pathlib import Path
from time import perf_counter
from typing import Protocol

from tokenizers import Tokenizer

from app.embedding.assets import ModelUnavailable, verified
from app.verification.assets import ASSETS, LABELS, SEQUENCE_LIMIT

OVERLAP = 48


@dataclass(frozen=True)
class Pair:
    evidence_ids: tuple[str, ...]
    premises: tuple[str, ...]
    hypothesis: str
    quotation_start: int | None = None


@dataclass(frozen=True)
class Limits:
    batch_size: int = 4
    windows: int = 3
    pairs: int = 96


@dataclass(frozen=True)
class Window:
    source_spans: tuple[tuple[int, int], ...]
    tokens: int
    scores: dict[str, float]
    premise_token_span: tuple[int, int] | None = None

    @property
    def label(self) -> str:
        return max(self.scores, key=self.scores.__getitem__)

    def validate(self) -> None:
        if (
            self.scores.keys() != set(LABELS.values())
            or any(not isfinite(v) or not 0 <= v <= 1 for v in self.scores.values())
            or not isclose(sum(self.scores.values()), 1.0, abs_tol=1e-5)
            or not 0 < self.tokens <= SEQUENCE_LIMIT
        ):
            raise ValueError("Invalid NLI output.")


@dataclass(frozen=True)
class Assessment:
    pair: Pair
    windows: tuple[Window, ...]
    complete: bool


@dataclass(frozen=True)
class Predictions:
    assessments: list[Assessment]
    model_load_ms: float = 0
    inference_ms: float = 0


class Provider(Protocol):
    def predict(
        self, pairs: Sequence[Pair], limits: Limits, cancelled: Callable[[], bool]
    ) -> Predictions: ...


class InferenceLimit(ValueError):
    pass


class LocalNLI:
    def __init__(self, directory: Path, threads: int):
        self.directory = directory
        self.threads = threads

    @cached_property
    def tokenizer(self) -> Tokenizer:
        native = Tokenizer.from_file(str(verified(self.directory, "tokenizer.json", ASSETS)))
        config = json.loads(verified(self.directory, "tokenizer_config.json", ASSETS).read_text())
        if config["model_max_length"] != SEQUENCE_LIMIT or native.token_to_id("<pad>") != 1:
            raise ModelUnavailable("Incompatible verifier tokenizer.")
        native.no_padding()
        native.no_truncation()
        first, second = ("sample premise", "sample hypothesis")
        plain = [native.encode(term, add_special_tokens=False).ids for term in (first, second)]
        if native.encode(first, second).ids != self.input_ids(*plain):
            raise ModelUnavailable("Incompatible verifier pair format.")
        return native

    @staticmethod
    def input_ids(premise: list[int], hypothesis: list[int]) -> list[int]:
        return [0, *premise, 2, 2, *hypothesis, 2]

    @cached_property
    def model(self):
        for name in ("config.json", "model.safetensors"):
            verified(self.directory, name, ASSETS)
        try:
            import torch
            from transformers import RobertaForSequenceClassification
        except ImportError:
            raise ModelUnavailable("Install the pinned CPU inference runtime.") from None
        if version("transformers") != "5.27.1" or torch.__version__.split("+")[0] != "2.16.0":
            raise ModelUnavailable("Incompatible verifier runtime.")
        torch.set_num_threads(self.threads)
        model = (
            RobertaForSequenceClassification.from_pretrained(
                self.directory, local_files_only=True, use_safetensors=True
            )
            .cpu()
            .eval()
        )
        if (
            model.config.id2label != LABELS
            or model.config.label2id != {label: i for i, label in LABELS.items()}
            or model.config.max_position_embeddings != SEQUENCE_LIMIT + 2
            or model.config.pad_token_id != 1
        ):
            raise ModelUnavailable("Incompatible verifier model configuration.")
        return model

    def inputs(self, pair: Pair, max_windows: int):
        hypothesis = self.tokenizer.encode(pair.hypothesis, add_special_tokens=False).ids
        budget = SEQUENCE_LIMIT - len(hypothesis) - self.tokenizer.num_special_tokens_to_add(True)
        if budget < 1:
            return [], False
        encoded = self.tokenizer.encode("\n\n".join(pair.premises), add_special_tokens=False)
        if not encoded.ids:
            return [], False
        # Joint premises must fit intact. Each constituent keeps its own character offsets.
        if len(pair.premises) > 1:
            if len(encoded.ids) > budget:
                return [], False
            return [
                (
                    self.input_ids(encoded.ids, hypothesis),
                    tuple((0, len(p)) for p in pair.premises),
                    (0, len(encoded.ids)),
                )
            ], True
        result = []
        start = 0
        size = len(encoded.ids)
        stride = budget - min(OVERLAP, budget // 2)
        for _ in range(max_windows):
            end = min(start + budget, size)
            offsets = (
                0 if start == 0 else min(a for a, _ in encoded.offsets[start:end]),
                len(pair.premises[0])
                if end == size
                else max(b for _, b in encoded.offsets[start:end]),
            )
            result.append(
                (self.input_ids(encoded.ids[start:end], hypothesis), (offsets,), (start, end))
            )
            if end == size:
                return result, True
            start += stride
        return result, False

    def score_batch(self, inputs: list[list[int]]) -> list[list[float]]:
        import torch

        width = max(map(len, inputs))
        ids = torch.tensor([item + [1] * (width - len(item)) for item in inputs])
        mask = torch.tensor([[1] * len(item) + [0] * (width - len(item)) for item in inputs])
        with torch.inference_mode():
            logits = self.model(input_ids=ids, attention_mask=mask).logits
            return logits.float().softmax(dim=-1).tolist()

    def predict(
        self, pairs: Sequence[Pair], limits: Limits, cancelled: Callable[[], bool] = lambda: False
    ) -> Predictions:
        if not pairs:
            return Predictions([])
        load_started = perf_counter()
        cold = "model" not in self.__dict__
        _ = self.tokenizer, self.model
        load_ms = (perf_counter() - load_started) * 1000 if cold else 0
        encoded = []
        groups = []
        for pair in pairs:
            if cancelled():
                raise InferenceLimit("Verification interrupted.")
            windows, complete = self.inputs(pair, limits.windows)
            if len(encoded) + len(windows) > limits.pairs:
                raise InferenceLimit("Verification exceeds its pair budget.")
            groups.append((len(encoded), len(windows), complete))
            encoded.extend(windows)
        start = perf_counter()
        scored = []
        for offset in range(0, len(encoded), limits.batch_size):
            if cancelled():
                raise InferenceLimit("Verification interrupted.")
            batch = encoded[offset : offset + limits.batch_size]
            predictions = self.score_batch([ids for ids, _, _ in batch])
            for (ids, spans, token_span), probabilities in zip(batch, predictions, strict=True):
                scores = dict(
                    zip(
                        [self.model.config.id2label[i] for i in range(len(LABELS))],
                        probabilities,
                        strict=True,
                    )
                )
                window = Window(spans, len(ids), scores, token_span)
                window.validate()
                scored.append(window)
        return Predictions(
            [
                Assessment(pair, tuple(scored[start : start + length]), complete)
                for pair, (start, length, complete) in zip(pairs, groups, strict=True)
            ],
            round(load_ms, 2),
            round((perf_counter() - start) * 1000, 2),
        )
