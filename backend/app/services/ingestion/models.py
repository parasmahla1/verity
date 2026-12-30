"""Explicit, pinned model setup for the optional local Docling parser."""

import os
from pathlib import Path

LAYOUT_REPO = "docling-project/docling-layout-heron"
TABLE_REPO = "docling-project/docling-models"
MODEL_REVISIONS = {
    LAYOUT_REPO: "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
    TABLE_REPO: "fc0f2d45e2218ea24bce5045f58a389aed16dc23",
}


def setup() -> None:
    from huggingface_hub import snapshot_download

    target = Path(os.environ["DOCLING_ARTIFACTS_PATH"])
    for repository, patterns in (
        (LAYOUT_REPO, ["config.json", "preprocessor_config.json", "model.safetensors"]),
        (TABLE_REPO, ["model_artifacts/tableformer/**"]),
    ):
        snapshot_download(
            repo_id=repository,
            revision=MODEL_REVISIONS[repository],
            allow_patterns=patterns,
            local_dir=target / repository.replace("/", "--"),
        )


if __name__ == "__main__":
    setup()
