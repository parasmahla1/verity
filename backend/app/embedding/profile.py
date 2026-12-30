from hashlib import sha256
from json import dumps
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

MODEL = "BAAI/bge-small-en-v1.5"
REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
TOKENIZER = "bge-small-en-v1.5"
TOKENIZERS_VERSION = "0.23.3"
TOKENIZER_HASH = "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"
DIMENSIONS = 384
INPUT_LIMIT = 512
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Profile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["local_bge"] = "local_bge"
    model: Literal["BAAI/bge-small-en-v1.5"] = MODEL
    revision: Literal["5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"] = REVISION
    dimensions: Literal[384] = DIMENSIONS
    tokenizer: Literal["bge-small-en-v1.5"] = TOKENIZER
    tokenizer_revision: Literal["5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"] = REVISION
    tokenizer_version: Literal["0.23.3"] = TOKENIZERS_VERSION
    max_input_tokens: Literal[512] = INPUT_LIMIT
    pooling: Literal["cls"] = "cls"
    normalised: Literal[True] = True
    document_format: Literal["identity"] = "identity"
    query_prefix: Literal["Represent this sentence for searching relevant passages: "] = (
        QUERY_PREFIX
    )
    runtime: Literal["transformers-5.27.1-torch-2.16-fp32-cpu"] = (
        "transformers-5.27.1-torch-2.16-fp32-cpu"
    )
    version: Literal[1] = 1

    @property
    def fingerprint(self) -> str:
        data = dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return sha256(data.encode()).hexdigest()

    @property
    def id(self) -> UUID:
        return uuid5(NAMESPACE_URL, f"verity:embedding:{self.fingerprint}")


BGE = Profile()
