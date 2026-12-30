"""Explicit installation of pinned public BGE assets. Inference is entirely local."""

import argparse
import os
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from app.embedding.profile import MODEL, REVISION, TOKENIZER_HASH

ASSETS = {
    "tokenizer.json": (711396, TOKENIZER_HASH),
    "config.json": (743, "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750"),
    "model.safetensors": (
        133466304,
        "3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad",
    ),
}


class ModelUnavailable(RuntimeError):
    pass


def model_directory() -> Path:
    configured = os.getenv("EMBEDDING_MODEL_CACHE_DIR")
    root = Path(configured) if configured else Path(__file__).resolve().parents[2] / ".embedding"
    return root / REVISION


def verified(path: Path, name: str) -> Path:
    target = path / name
    size, expected = ASSETS[name]
    try:
        if target.stat().st_size == size:
            with target.open("rb") as file:
                if file_digest(file, "sha256").hexdigest() == expected:
                    return target
    except OSError:
        pass
    raise ModelUnavailable("The pinned local BGE assets are missing or invalid.")


def install(path: Path, names: tuple[str, ...]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for name in names:
        try:
            verified(path, name)
            continue
        except ModelUnavailable:
            pass
        expected_size, expected_hash = ASSETS[name]
        url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}?download=true"
        with NamedTemporaryFile(dir=path, delete=False) as output:
            staged = Path(output.name)
            try:
                digest, size = sha256(), 0
                with urlopen(url, timeout=60) as response:
                    while block := response.read(1024 * 1024):
                        size += len(block)
                        if size > expected_size:
                            raise ModelUnavailable(
                                "The downloaded BGE asset exceeds its pinned size."
                            )
                        digest.update(block)
                        output.write(block)
                if (size, digest.hexdigest()) != (expected_size, expected_hash):
                    raise ModelUnavailable("The downloaded BGE asset failed verification.")
                output.close()
                staged.chmod(0o644)
                staged.replace(path / name)
            finally:
                staged.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer-only", action="store_true")
    args = parser.parse_args()
    install(model_directory(), ("tokenizer.json",) if args.tokenizer_only else tuple(ASSETS))
