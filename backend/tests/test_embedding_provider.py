from math import hypot
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.chunking.engine import count, generate
from app.chunking.types import Element, ParsedInput
from app.core.config import Settings
from app.embedding.assets import ModelUnavailable, model_directory
from app.embedding.profile import BGE, Profile
from app.embedding.provider import (
    InputTooLong,
    InvalidVector,
    LocalBGEEmbeddingProvider,
    unit_vector,
)
from app.services.chunking.jobs import defaults, native_defaults
from app.services.embeddings.runner import Input, batches


@pytest.mark.parametrize("vector", [[1.0], [0.0] * 384, [float("nan")] * 384, [float("inf")] * 384])
def test_rejects_invalid_vectors(vector):
    with pytest.raises(InvalidVector):
        unit_vector(vector)


def test_vector_normalisation_and_profile():
    vector = unit_vector([1.0, 2.0, 3.0] * 128)
    assert hypot(*vector) == pytest.approx(1.0)
    assert len(vector) == BGE.dimensions == 384
    assert BGE.id == Profile.model_validate(BGE.model_dump()).id
    assert BGE.fingerprint == Profile().fingerprint
    for kwargs in (
        {"dimensions": 512},
        {"document_format": "prefix"},
        {"normalised": False},
        {"revision": "main"},
    ):
        with pytest.raises(ValidationError):
            Profile(**kwargs)


def test_missing_assets_and_oversize_is_rejected_before_model_load(tmp_path):
    empty = LocalBGEEmbeddingProvider(tmp_path)
    assert empty.embed_documents([]) == []
    with pytest.raises(ModelUnavailable):
        empty.count_input_tokens("Example")
    provider = LocalBGEEmbeddingProvider(model_directory())
    assert provider.count_input_tokens("") == 2
    assert provider.count_input_tokens("experiment " * 510) == 512
    with pytest.raises(InputTooLong):
        provider.embed_documents(["experiment " * 511])
    assert provider.model is None


def test_padded_batch_budget_and_order():
    items = [Input(uuid4(), "data", tokens) for tokens in (300, 150, 490, 90, 100)]
    result = list(batches(items, 3, 700))
    assert [len(batch) for batch in result] == [2, 1, 2]
    assert [item for batch in result for item in batch] == items


def test_bge_strategies_recount_input_preserve_offsets_and_legacy_ids(settings):
    text = "drug response spectrophotometry 検査 🧪. " * 150
    parsed = ParsedInput(uuid4(), (Element(1, text, pages=(1,)),))
    provider = LocalBGEEmbeddingProvider(model_directory())
    assert count(text) != provider.count_input_tokens(text)
    for strategy in ("fixed", "structure"):
        config = native_defaults(settings, strategy)
        legacy = defaults(settings, strategy)
        before = generate(parsed, legacy)
        native = generate(parsed, config)
        assert len(native) > 1 and native == generate(parsed, config)
        assert not {item.id for item in before} & {item.id for item in native}
        assert before == generate(parsed, legacy)
        covered = set()
        for item in native:
            assert item.token_count == provider.count_input_tokens(item.text) <= 480
            for part in item.source_segments:
                assert (
                    item.text[part.chunk_text_start : part.chunk_text_end]
                    == (text[part.element_text_start : part.element_text_end])
                )
                covered.update(range(part.element_text_start, part.element_text_end))
        assert covered == set(range(len(text)))
    assert (
        native_defaults(settings, "fixed").max_chunk_tokens
        == native_defaults(settings, "structure").max_chunk_tokens
    )


@pytest.mark.parametrize(
    "limits",
    [
        {"embedding_batch_size": 0},
        {"embedding_chunk_tokens": 513},
        {"embedding_timeout_seconds": 350, "embedding_lease_seconds": 360},
    ],
)
def test_rejects_incompatible_embedding_worker_limits(settings, limits):
    with pytest.raises(ValidationError):
        Settings.model_validate(settings.model_dump() | limits)
