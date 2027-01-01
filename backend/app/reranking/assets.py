"""Install the pinned BGE cross-encoder assets explicitly."""

import os
from pathlib import Path

from app.embedding.assets import install

MODEL = "BAAI/bge-reranker-base"
REVISION = "2cfc18c9415c912f9d8155881c133215df768a70"
SEQUENCE_LIMIT = 512
WINDOW_OVERLAP = 32
INPUT_POLICY = "xlm-roberta-pair-max-window-v1"
ASSETS = {
    "config.json": (799, "289adf7ada1eb6b4afa7589a48a032d45a076cf2e46dcdb3b4cabc33be14f708"),
    "tokenizer.json": (
        17098107,
        "9eb652ac4e40cc093272bbbe0f55d521cf67570060227109b5cdc20945a4489e",
    ),
    "model.safetensors": (
        1112206140,
        "ced967c45fd1902eb92716c9ceeca7c95a936770ea9db611f5a841b926e33fbd",
    ),
}


def model_directory() -> Path:
    configured = os.getenv("RERANKER_MODEL_CACHE_DIR")
    root = Path(configured) if configured else Path(__file__).resolve().parents[2] / ".reranker"
    return root / REVISION


if __name__ == "__main__":
    install(model_directory(), tuple(ASSETS), assets=ASSETS, model=MODEL, revision=REVISION)
