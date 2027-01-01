"""Pinned, explicitly installed English NLI checkpoint."""

import os
from pathlib import Path

from app.embedding.assets import install

MODEL = "cross-encoder/nli-MiniLM2-L6-H768"
REVISION = "b95119ce93d3e065de6214e38cd4a97b0f2f2c6d"
SEQUENCE_LIMIT = 512
LABELS = {0: "contradiction", 1: "entailment", 2: "neutral"}
ASSETS = {
    "config.json": (875, "8b0e41caff7567c0f53e6983f35591c3dec59507c9173ab125c5823394fb57f3"),
    "tokenizer.json": (1356048, "82139106e603ee4e1d5bc99d056ccbed5a92bc24848b1b5a7137c26e00d0dbf6"),
    "tokenizer_config.json": (
        330,
        "e06f5c3c435fc0255b08b5574cd574eec685390f60c85b27f83d785eb8ecaaa1",
    ),
    "model.safetensors": (
        328499560,
        "ec9c5b6a08b60d7a01b465c7ed44b496244dfd1bed3274c95875a74cea89ab35",
    ),
}


def model_directory() -> Path:
    configured = os.getenv("NLI_MODEL_CACHE_DIR")
    root = Path(configured) if configured else Path(__file__).resolve().parents[2] / ".verifier"
    return root / REVISION


if __name__ == "__main__":
    install(model_directory(), tuple(ASSETS), assets=ASSETS, model=MODEL, revision=REVISION)
