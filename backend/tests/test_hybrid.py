import asyncio
import os
from dataclasses import replace
from threading import Event
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from tokenizers import Tokenizer, models, pre_tokenizers, processors

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.reranking.assets import SEQUENCE_LIMIT, model_directory
from app.reranking.model import (
    Limits,
    LocalReranker,
    RerankingLimit,
    Score,
    ScoredBatch,
    passage_windows,
)
from app.services.research.hybrid import Candidate, RankedPool, Ranking, finalize, fuse
from app.services.research.reranking import RerankExecutor
from app.services.research.retrieval import SearchRequest, Source, configure


def source(number, rank, *, semantic=True):
    identity = UUID(int=number)
    item = Source(
        identity,
        uuid4(),
        "Fixture.pdf",
        uuid4(),
        uuid4(),
        "pymupdf",
        "2",
        "Identical text",
        5,
        1,
        1,
        [],
        [],
        "exact",
        0.1 if semantic else None,
        rank,
    )
    return Candidate(
        item,
        Ranking(semantic_rank=rank) if semantic else Ranking(lexical_rank=rank, lexical_score=5),
    )


def test_rank_fusion_preserves_separate_provenance_and_scores():
    semantic = [source(1, 1), source(2, 2), source(3, 3)]
    lexical = [
        source(3, 1, semantic=False),
        source(4, 2, semantic=False),
        source(1, 3, semantic=False),
    ]
    candidates = fuse(semantic, lexical, 60)
    assert [item.source.chunk_id.int for item in candidates] == [1, 3, 2, 4]
    first, third, *_ = candidates
    assert first.ranking.fusion_score == pytest.approx(1 / 61 + 1 / 63)
    assert first.ranking.semantic_rank == 1 and first.ranking.lexical_rank == 3
    assert first.source.document_id == semantic[0].source.document_id
    assert third.ranking.lexical_score == 5
    assert fuse(semantic, [], 20)[0].ranking.fusion_score == pytest.approx(1 / 21)
    assert fuse([], [], 60) == []
    repeated = [replace(item, ranking=Ranking(lexical_rank=item.source.rank)) for item in semantic]
    assert fuse(semantic, repeated, 60)[0].ranking.fusion_score == pytest.approx(2 / 61)
    assert [
        item.source.chunk_id.int
        for item in fuse([source(8, 1)], [source(7, 1, semantic=False)], 60)
    ] == [7, 8]


def test_hybrid_profile_limits_and_historical_embedding_fingerprint(settings):
    baseline = configure(settings, SearchRequest(question="A study"))
    assert (
        baseline.fingerprint == "0be03152bee33c54d586c3dbf9dc9e334c52f26428972fdb25bc46ddd9efc714"
    )
    hybrid = configure(settings, SearchRequest(question="A study", retrieval_strategy="hybrid"))
    assert hybrid.fingerprint != baseline.fingerprint
    changed = settings.model_copy(update={"retrieval_rrf_k": 25})
    assert (
        hybrid.fingerprint
        != configure(
            changed, SearchRequest(question="A study", retrieval_strategy="hybrid")
        ).fingerprint
    )
    with pytest.raises(ApplicationError, match="fusion pool"):
        configure(settings, SearchRequest(question="Test", retrieval_strategy="hybrid", top_k=21))
    with pytest.raises(ApplicationError, match="no vector index"):
        configure(
            settings,
            SearchRequest(question="Test", retrieval_strategy="lexical", mode="approximate"),
        )
    with pytest.raises(ValidationError):
        Settings.model_validate(settings.model_dump() | {"reranker_max_candidates": 7})


def test_reranking_changes_final_ranks_without_losing_pool(settings):
    config = configure(
        settings, SearchRequest(question="A study", retrieval_strategy="hybrid_reranked", top_k=1)
    )
    candidates = fuse([source(1, 1), source(2, 2), source(3, 3)], [], 60)
    result = finalize(
        config,
        RankedPool(candidates, candidates[:2], {}),
        ScoredBatch(
            [
                Score(-0.5, 33, 1),
                Score(4, 512, 2),
            ],
            0,
            23,
        ),
    )
    assert [item.chunk_id.int for item in result.final] == [2]
    assert result.candidates[0].ranking.fusion_rank == 2
    assert result.candidates[0].ranking.final_rank == 1
    assert result.candidates[-1].ranking.reranker_rank is None
    assert result.metrics["reranker_pair_count"] == 3
    assert result.metrics["actual_strategy"] == "hybrid_reranked"


def fake_tokenizer():
    vocabulary = {"<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3, "query": 4, "text": 5, "gold": 6}
    tokeniser = Tokenizer(models.WordLevel(vocabulary, unk_token="<unk>"))
    tokeniser.pre_tokenizer = pre_tokenizers.Whitespace()
    tokeniser.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>",
        pair="<s> $A </s> </s> $B </s>",
        special_tokens=[("<s>", 0), ("</s>", 2)],
    )
    return tokeniser


def test_passage_windows_keep_every_token_and_use_bounded_overlap():
    tokens = list(range(1190))
    windows = passage_windows(tokens, 500, 3)
    assert [len(window) for window in windows] == [500, 500, 254]
    assert windows[0][-32:] == windows[1][:32]
    assert {value for window in windows for value in window} == set(tokens)
    with pytest.raises(RerankingLimit):
        passage_windows(tokens, 500, 2)
    with pytest.raises(RerankingLimit):
        passage_windows(tokens, 0, 32)


def test_native_pair_budgets_batch_associations_and_bad_scores(tmp_path, monkeypatch):
    model = LocalReranker(tmp_path, 2)
    model.__dict__.update(tokenizer=fake_tokenizer(), model=object())
    batches = []

    def logits(pairs):
        batches.append(pairs)
        return [float(6 in pair) * 9 for pair in pairs]

    monkeypatch.setattr(model, "score_batch", logits)
    score = model.score("query query", ["text " * 700 + "gold", "text"], Limits(2, 2, 3, 4))
    assert score.scores == [Score(9, 512, 2), Score(0, 7, 1)]
    assert list(map(len, batches)) == [2, 1]
    assert all(pair[:5] == [0, 4, 4, 2, 2] and pair[-1] == 2 for batch in batches for pair in batch)
    with pytest.raises(RerankingLimit):
        model.score("query " * 512, ["text"], Limits(2, 2, 3, 4))
    with pytest.raises(RerankingLimit):
        model.score("query", ["text " * 700], Limits(2, 2, 3, 1))
    monkeypatch.setattr(model, "score_batch", lambda _: [float("nan")])
    with pytest.raises(ValueError, match="invalid scores"):
        model.score("query", ["text"], Limits(2, 2, 3, 4))


@pytest.mark.anyio
async def test_reranker_missing_assets_and_timeout(settings, tmp_path, monkeypatch):
    executor = RerankExecutor(settings)
    executor.model = LocalReranker(tmp_path, 2)
    stopped = Event()

    def busy(_question, _passages, _limits, cancelled):
        while not cancelled():
            stopped.wait(0.002)
        stopped.set()

    try:
        with pytest.raises(ApplicationError) as missing:
            await executor.rerank("Question", ["Passage"])
        assert missing.value.code == "reranker_unavailable"
        assert str(tmp_path) not in str(missing.value)
        monkeypatch.setattr(executor.model, "score", busy)
        executor.timeout = 0.02
        with pytest.raises(ApplicationError) as timeout:
            await executor.rerank("Question", ["Passage"])
        assert timeout.value.code == "reranker_timeout"
        await asyncio.wait_for(asyncio.to_thread(stopped.wait, 1), 1)
        assert stopped.is_set()
    finally:
        executor.close()


@pytest.mark.real_reranker
def test_real_reranker_orders_synthetic_passages_and_scores_full_windows():
    if not os.getenv("VERITY_REAL_RERANKER"):
        pytest.skip("Set VERITY_REAL_RERANKER=1 with the pinned model cache.")
    runner = LocalReranker(model_directory(), 2)
    question = "What is the temperature of the freezer holding samples?"
    relevant = "The freezer holding these samples is cooled to minus twenty degrees Celsius."
    passages = [
        relevant,
        "A tournament referee awards points to the basketball teams.",
        "The inventory was audited. " * 180 + relevant,
    ]
    limits = Limits(4, 3, 8, 24)
    cold = runner.score(question, passages, limits)
    warm = runner.score(question, passages, limits)
    assert cold.scores[0].logit > cold.scores[1].logit
    assert cold.scores[2].input_tokens == SEQUENCE_LIMIT and cold.scores[2].windows == 3
    assert cold.scores[2].logit > cold.scores[1].logit
    assert cold.model_load_ms > 0 and warm.model_load_ms == 0
    assert [score.logit for score in cold.scores] == pytest.approx(
        [score.logit for score in warm.scores]
    )
    print(f"CPU reranker cold load {cold.model_load_ms} ms; warm inference {warm.inference_ms} ms.")
