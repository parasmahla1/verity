"""Run the development parameter comparison and frozen held-out retrieval ablations."""

import argparse
import json
import os
import platform
import resource
import sys
from collections.abc import Callable
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import UUID

from app.core.config import Settings
from app.db.session import create_database_engine
from app.models.ingestion import ParsedDocument, ParsedElement
from app.reranking.assets import MODEL, REVISION, model_directory
from app.reranking.model import LocalReranker
from app.services.research.generation import build_context
from app.services.research.hybrid import collect, elapsed, finalize
from app.services.research.inference import QueryEncoder
from app.services.research.reranking import configured_limits
from app.services.research.retrieval import SearchRequest, configure
from hybrid_fixture import CORPUS, NOTES, QUESTIONS, anchors, write_corpus
from retrieval_benchmark import latency, metrics, relevance
from sqlalchemy import select, text
from sqlalchemy.orm import Session

VARIANTS = {
    "balanced": (30, 30, 20, 60),
    "compact": (15, 15, 10, 60),
    "lexical-depth": (15, 30, 20, 20),
}
ABLATIONS = {
    "E0": ("fixed", "semantic"),
    "E1": ("structure", "semantic"),
    "L0": ("structure", "lexical"),
    "E2": ("structure", "hybrid"),
    "E3": ("structure", "hybrid_reranked"),
}


def intervals_for(db, workspace, docs):
    intervals = {}
    parser = {}
    for label, doc in docs.items():
        parsed = db.scalar(
            select(ParsedDocument).where(
                ParsedDocument.workspace_id == workspace,
                ParsedDocument.document_id == doc,
            )
        )
        if parsed is None:
            raise ValueError(f"Expected one active parsed fixture for {label}")
        profile = (parsed.parser_name, parsed.parser_version, parsed.parser_config)
        if parser and next(iter(parser.values())) != profile:
            raise ValueError("Benchmark documents must share a parser configuration.")
        parser[label] = profile
        elements = db.scalars(
            select(ParsedElement).where(ParsedElement.parsed_document_id == parsed.id)
        ).all()
        for key, passage in anchors(label):
            locations = []
            for element in elements:
                offset = element.source_text.find(passage)
                if offset >= 0:
                    locations.append(
                        (doc, parsed.id, element.reading_order, offset, len(passage))
                    )
            if len(locations) != 1:
                raise ValueError(f"Missing or ambiguous gold interval {key}: {passage}")
            intervals[key] = locations[0]
    return intervals, next(iter(parser.values()))


def score_run(result, config, question, intervals, output_tokens):
    if not question.gold:
        return None
    ranks = relevance(result.final, question.gold, intervals)
    context = build_context(
        question.question, result.final, config.context_token_budget, output_tokens
    )
    included = [item.source for item in context.selections if item.evidence_id]
    measurements = metrics(ranks, question.gold, config.top_k)
    measurements |= {
        f"recall_at_{k}": metrics(ranks, question.gold, k)["recall"]
        for k in (1, 3, 5, 8)
    }
    active_phases = {"candidate_union", "context"}
    if config.retrieval_strategy != "lexical":
        active_phases.add("semantic_pool")
    if config.pipeline:
        active_phases.add("lexical_pool")
    if config.pipeline and config.pipeline.fusion_candidate_k:
        active_phases.add("fused_pool")
    if config.retrieval_strategy == "hybrid_reranked":
        active_phases.add("reranked_pool")
    for phase, candidates in {
        "semantic_pool": [
            item.source for item in result.candidates if item.ranking.semantic_rank
        ],
        "lexical_pool": [
            item.source for item in result.candidates if item.ranking.lexical_rank
        ],
        "candidate_union": [item.source for item in result.candidates],
        "fused_pool": [
            item.source
            for item in result.candidates
            if config.pipeline
            and config.pipeline.fusion_candidate_k
            and item.ranking.fusion_rank
            and item.ranking.fusion_rank <= config.pipeline.fusion_candidate_k
        ],
        "reranked_pool": [
            item.source for item in result.candidates if item.ranking.reranker_rank
        ],
        "context": included,
    }.items():
        if phase in active_phases:
            value = metrics(
                relevance(candidates, question.gold, intervals),
                question.gold,
                max(1, len(candidates)),
            )
            measurements[f"{phase}_recall"] = value["recall"]
            if phase == "context":
                measurements["context_precision"] = value["precision"]
        else:
            measurements[f"{phase}_recall"] = None
    measurements["all_gold_found"] = float(measurements["recall"] == 1)
    return measurements


def summarise(rows, config):
    scores = [item["quality"] for item in rows if item["quality"] is not None]
    quality = {}
    for key in scores[0] if scores else []:
        values = [item[key] for item in scores if item[key] is not None]
        quality[key] = round(mean(values), 4) if values else None
    timings = {}
    for key in sorted(
        {key for row in rows for key in row["timings"] if key.endswith("_ms")}
    ):
        if key.endswith("_model_load_ms"):
            continue
        values = [row["timings"][key] for row in rows if key in row["timings"]]
        if key in {"reranker_inference_ms", "retrieval_total_ms"}:
            values = [
                row["timings"][key]
                for row in rows
                if key in row["timings"]
                and not row["timings"].get("reranker_model_load_ms")
            ]
        timings[key] = latency(values) if values else None
    counts = {}
    for key in (
        "semantic_candidate_count",
        "lexical_candidate_count",
        "candidate_overlap",
        "fused_candidate_count",
        "reranked_candidate_count",
        "reranker_pair_count",
        "candidate_count",
    ):
        values = [row["timings"][key] for row in rows if key in row["timings"]]
        counts[key] = (
            {"mean": round(mean(values), 2), "max": max(values)} if values else None
        )
    return {
        "configuration": config.record(),
        "fingerprint": config.fingerprint,
        "answerable": len(scores),
        "unanswerable": sum(not row["answerable"] for row in rows),
        "failed_or_empty_reranker": sum(bool(row.get("failure")) for row in rows),
        "vector_fallbacks": sum(
            bool(row["timings"].get("fallback_reason")) for row in rows
        ),
        "quality": quality,
        "warm_timings": timings,
        "counts": counts,
        "reranker_cold_load_ms": max(
            row["timings"].get("reranker_model_load_ms", 0) for row in rows
        ),
        "questions": rows,
    }


def row_for(result, config, question, intervals, settings, timing):
    return {
        "id": question.identifier,
        "category": question.category,
        "answerable": question.answerable,
        "gold": question.gold,
        "quality": score_run(
            result, config, question, intervals, settings.llm_max_output_tokens
        ),
        "timings": timing | result.metrics,
    }


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def environment():
    cpuinfo = Path("/proc/cpuinfo")
    memory = Path("/proc/meminfo")
    return {
        "platform": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "cpu": next(
            (
                line.split(":", 1)[1].strip()
                for line in cpuinfo.read_text().splitlines()
                if line.startswith("model name")
            ),
            platform.processor(),
        )
        if cpuinfo.exists()
        else platform.processor(),
        "memory": [
            line
            for line in memory.read_text().splitlines()
            if line.startswith(("MemTotal", "MemAvailable"))
        ]
        if memory.exists()
        else [],
    }


def benchmark(db, settings, workspace, docs, progress: Callable[[str], None] = print):
    if set(docs) != CORPUS.keys() or len(set(docs.values())) != len(CORPUS):
        raise ValueError("Supply one distinct document ID per benchmark report.")
    with db.begin():
        parsed, parser = intervals_for(db, workspace, docs)
    engine = QueryEncoder(settings)
    reranker = LocalReranker(model_directory(), settings.embedding_cpu_threads)
    setup = environment()
    required_k = 8
    vector_cache = {}
    lexical_settings = settings.model_copy(
        update={"retrieval_default_profile": "semantic"}
    )
    question_groups = {
        split: [question for question in QUESTIONS if question.split == split]
        for split in ("dev", "heldout")
    }

    def run(question, config):
        vector, embedding = (
            (None, {})
            if config.retrieval_strategy == "lexical"
            else vector_cache[question.identifier]
        )
        if vector is not None:
            embedding = embedding | {
                "query_embedding_ms": round(
                    embedding["query_embedding_ms"] - embedding["query_model_load_ms"],
                    2,
                ),
            }
        started = perf_counter()
        with db.begin():
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            pool = collect(
                db, workspace, config, list(docs.values()), question.question, vector
            )
        timing = embedding | {
            "retrieval_total_ms": elapsed(started)
            + embedding.get("query_embedding_ms", 0)
        }
        return pool, timing

    def profile(cfg, strategy, retrieval):
        return configure(
            cfg,
            SearchRequest(
                question="Benchmark",
                retrieval_strategy=retrieval,
                strategy=strategy,
                mode="exact",
                top_k=required_k,
            ),
        )

    def embeddings(questions):
        for question in questions:
            vector_cache[question.identifier] = engine.encode(question.question)

    try:
        embeddings(question_groups["dev"])
        development = {}
        for label, values in VARIANTS.items():
            sk, lk, fk, rrf = values
            cfg = lexical_settings.model_copy(
                update={
                    "retrieval_semantic_candidate_k": sk,
                    "retrieval_lexical_candidate_k": lk,
                    "retrieval_fusion_candidate_k": fk,
                    "retrieval_rrf_k": rrf,
                }
            )
            config = profile(cfg, "structure", "hybrid")
            rows = []
            for question in question_groups["dev"]:
                pool, timing = run(question, config)
                rows.append(
                    row_for(
                        finalize(config, pool), config, question, parsed, cfg, timing
                    )
                )
            development[label] = (cfg, summarise(rows, config))
            progress(f"development parameter set {label} complete")

        # Same Top-K and stable selection rule across variants. No held-out query has been evaluated yet.
        chosen = max(
            development,
            key=lambda label: (
                development[label][1]["quality"]["ndcg"],
                development[label][1]["quality"]["recall"],
                -development[label][0].retrieval_fusion_candidate_k,
            ),
        )
        chosen_settings = development[chosen][0]
        progress(f"selected {chosen} from development queries")
        configs = {
            label: profile(chosen_settings, strategy, retrieval)
            for label, (strategy, retrieval) in ABLATIONS.items()
        }
        split_results = {}
        for split, questions in question_groups.items():
            if split == "heldout":
                embeddings(questions)
            outcomes = {label: [] for label in configs}
            for question in questions:
                for label in ("E0", "E1", "L0", "E2"):
                    config = configs[label]
                    pool, timing = run(question, config)
                    outcomes[label].append(
                        row_for(
                            finalize(config, pool),
                            config,
                            question,
                            parsed,
                            settings,
                            timing,
                        )
                    )
                config = configs["E3"]
                start = perf_counter()
                if pool.pool:
                    scores = reranker.score(
                        question.question,
                        [item.source.text for item in pool.pool],
                        configured_limits(chosen_settings),
                    )
                    assert len(scores.scores) == len(pool.pool)
                    runtime = elapsed(start)
                    reranked = finalize(config, pool, scores)
                    outcomes["E3"].append(
                        row_for(
                            reranked,
                            config,
                            question,
                            parsed,
                            chosen_settings,
                            timing
                            | {
                                "reranking_ms": runtime,
                                "retrieval_total_ms": timing["retrieval_total_ms"]
                                + runtime,
                            },
                        )
                    )
                else:
                    outcomes["E3"].append(
                        row_for(
                            finalize(config, pool),
                            config,
                            question,
                            parsed,
                            chosen_settings,
                            timing,
                        )
                        | {"failure": "empty_fused_pool"}
                    )
                progress(f"{split} {question.identifier} complete")
            split_results[split] = {
                label: summarise(rows, configs[label])
                for label, rows in outcomes.items()
            }
        return {
            "report_version": 1,
            "environment": setup
            | {
                "cpu_threads": settings.embedding_cpu_threads,
                "peak_process_rss_ru_maxrss": resource.getrusage(
                    resource.RUSAGE_SELF
                ).ru_maxrss,
                "rss_units": "KiB on Linux; bytes on macOS",
            },
            "corpus_sha256": digest([CORPUS, NOTES]),
            "questions_sha256": digest([asdict(q) for q in QUESTIONS]),
            "parser": parser,
            "reranker": {"model": MODEL, "revision": REVISION},
            "query_model_load_ms": max(
                entry[1]["query_model_load_ms"] for entry in vector_cache.values()
            ),
            "selected_development_profile": chosen,
            "development_parameters": {
                key: result for key, (_, result) in development.items()
            },
            "splits": split_results,
        }
    finally:
        engine.close()


def markdown(report):
    lines = ["# Verity hybrid retrieval ablation", ""]
    for split, rows in report["splits"].items():
        lines.extend(
            [
                f"## {split.title()}",
                "",
                "| Profile | Recall@8 | MRR | nDCG@8 | Precision@8 | Retrieval p50 / p95 (ms) |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for label, result in rows.items():
            scores = result["quality"]
            warm = result["warm_timings"]["retrieval_total_ms"]
            lines.append(
                f"| {label} | {scores['recall_at_8']:.4f} | {scores['mrr']:.4f} | "
                f"{scores['ndcg']:.4f} | {scores['precision']:.4f} | {warm['p50']} / {warm['p95']} |"
            )
        lines.append("")
    lines.append(
        f"Selected on development nDCG@8 and Recall@8: **{report['selected_development_profile']}**."
    )
    return "\n".join(lines) + "\n"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--write-corpus", type=Path)
    cli.add_argument("--workspace-id", type=UUID)
    cli.add_argument("--doc", nargs=2, action="append", metavar=("LABEL", "UUID"))
    cli.add_argument("--json", type=Path)
    cli.add_argument("--markdown", type=Path)
    args = cli.parse_args()
    if args.write_corpus:
        write_corpus(args.write_corpus)
        return
    if not args.workspace_id or not args.doc:
        cli.error("Supply --workspace-id and one --doc entry for each fixture.")
    settings = Settings()
    engine = create_database_engine(settings)
    with Session(engine) as db:
        report = benchmark(
            db,
            settings,
            args.workspace_id,
            {key: UUID(value) for key, value in args.doc},
            lambda event: print(event, file=sys.stderr, flush=True),
        )
    engine.dispose()
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    output = markdown(report)
    if args.markdown:
        args.markdown.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
