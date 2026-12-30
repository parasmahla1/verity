"""A local, explicitly installed cl100k_base vocabulary."""

import argparse
import os
from base64 import b64decode
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

import tiktoken
from tokenizers import Tokenizer

TOKENIZER_NAME = "cl100k_base"
TOKENIZER_VERSION = "0.12.0"
VOCAB_HASH = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"
VOCAB_LIMIT = 2 * 1024 * 1024
PATTERN = (
    r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}"
    r"| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s"
)


class TokenizerUnavailable(RuntimeError):
    pass


def asset_path() -> Path:
    directory = os.getenv("VERITY_TOKENIZER_DATA")
    root = Path(directory) if directory else Path(__file__).resolve().parents[2] / ".tokenizer"
    return root / f"{TOKENIZER_NAME}.tiktoken"


@lru_cache(maxsize=1)
def tokenizer() -> tiktoken.Encoding:
    path = asset_path()
    try:
        with path.open("rb") as file:
            asset = file.read(VOCAB_LIMIT + 1)
    except OSError:
        raise TokenizerUnavailable("Install the locked tokenizer vocabulary.") from None
    if sha256(asset).hexdigest() != VOCAB_HASH or version("tiktoken") != TOKENIZER_VERSION:
        raise TokenizerUnavailable("The installed tokenizer differs from its pinned revision.")
    ranks = {
        b64decode(token): int(rank) for token, rank in (line.split() for line in asset.splitlines())
    }
    return tiktoken.Encoding(
        name=TOKENIZER_NAME, pat_str=PATTERN, mergeable_ranks=ranks, special_tokens={}
    )


def install() -> None:
    path = asset_path()
    if path.is_file():
        try:
            tokenizer()
            return
        except TokenizerUnavailable:
            pass
    with urlopen(VOCAB_URL, timeout=20) as response:
        asset = response.read(VOCAB_LIMIT + 1)
    if sha256(asset).hexdigest() != VOCAB_HASH:
        raise TokenizerUnavailable("Downloaded vocabulary failed its SHA-256 check.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        target = Path(file.name)
        try:
            file.write(asset)
            file.close()
            target.chmod(0o644)
            target.replace(path)
        finally:
            target.unlink(missing_ok=True)
    tokenizer()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Install the pinned, local chunking tokenizer.")
    parser.add_argument("--install", action="store_true", required=True)
    parser.parse_args()
    install()


def native() -> Tokenizer:
    from app.embedding.assets import ModelUnavailable, model_directory
    from app.embedding.provider import native_tokenizer

    try:
        return native_tokenizer(model_directory())
    except ModelUnavailable:
        raise TokenizerUnavailable("Install the pinned BGE tokenizer vocabulary.") from None


@dataclass(frozen=True)
class ChunkTokenizer:
    uses_bge: bool = False

    def count(self, text: str, *, special: bool = True) -> int:
        if self.uses_bge:
            return len(native().encode(text, add_special_tokens=special).ids) if text else 0
        return len(tokenizer().encode_ordinary(text))

    def cuts(self, text: str) -> list[tuple[int, int]]:
        if self.uses_bge:
            encoded = native().encode(text, add_special_tokens=False)
            return [(right, index) for index, (_, right) in enumerate(encoded.offsets, 1)]
        encoding = tokenizer()
        encoded = text.encode("utf-8")
        result = []
        character = start = 0
        for index, token in enumerate(encoding.encode_ordinary(text), 1):
            end = start + len(encoding.decode_single_token_bytes(token))
            character += sum(byte & 0xC0 != 0x80 for byte in encoded[start:end])
            start = end
            if end == len(encoded) or encoded[end] & 0xC0 != 0x80:
                result.append((character, index))
        return result
