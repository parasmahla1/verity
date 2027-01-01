"""A hand-authored semantic retrieval fixture and exact/HNSW benchmark."""

import argparse
import json
import platform
from hashlib import sha256
from math import ceil, log2
from pathlib import Path
from statistics import mean, median
from uuid import UUID

import pymupdf
from app.core.config import Settings
from app.db.session import create_database_engine
from app.embedding.assets import model_directory
from app.embedding.profile import BGE
from app.embedding.provider import provider
from app.models.ingestion import ParsedDocument, ParsedElement
from app.services.research.inference import QueryEncoder
from app.services.research.retrieval import SearchRequest, configure, retrieve
from sqlalchemy import select
from sqlalchemy.orm import Session

SOURCES = {
    "water": [
        (
            "Copper basin",
            "the basin lost 18 millilitres",
            "A copper evaporation basin sat in a ventilated shed. Each morning the basin was weighed and the loss converted to millilitres.",
        ),
        (
            "Blank vessel",
            "the sealed control lost 2 millilitres",
            "A sealed vessel provided the evaporation control. Both vessels began with water from the same supply.",
        ),
        (
            "Temperature",
            "the room stayed at 22 degrees Celsius",
            "The laboratory recorded ambient temperature before each reading. Measurement conditions were held steady throughout the trial.",
        ),
        (
            "Storage",
            "the samples were stored for fourteen days",
            "A separate log described the storage procedure. Each sample bottle had an identification label and a dated cap.",
        ),
    ],
    "forest": [
        (
            "Canopy",
            "the northern canopy covered 64 percent",
            "Two transects measured the proportion of the hillside under a forest canopy. Field teams recorded cover along the northern slope.",
        ),
        (
            "Restoration",
            "they planted 120 alder seedlings",
            "A restoration crew planted alder along the stream bank. The planting group recorded which species and how many seedlings were used.",
        ),
        (
            "Survey",
            "the team returned every six weeks",
            "Field staff recorded survival during repeat surveys. They used the same observation sites during every visit.",
        ),
        (
            "Soil",
            "soil moisture averaged 31 percent",
            "Moisture probes were placed under the trees along the lower trail. Readings from the probes were combined for the report.",
        ),
    ],
    "coastal": [
        (
            "Tidal gauge",
            "the tide rose by 42 centimetres",
            "The tide gauge recorded the morning water level near the pier. Staff compared the readings immediately before and after the incoming tide.",
        ),
        (
            "Salinity",
            "the eastern inlet measured 29 parts per thousand",
            "A hand-held salinity meter was used at the inlet. The eastern reading was entered in the coastal monitoring notebook.",
        ),
        (
            "Weather",
            "the coastal station recorded a west wind",
            "The coast team also logged local conditions near the pier. The direction of the wind was recorded in the station diary.",
        ),
        (
            "Bird survey",
            "the crew counted nine oystercatchers",
            "A shorebird survey began at dawn while the exposed mud flats were visible. The crew identified each individual observed on the flats.",
        ),
    ],
}

QUESTIONS = [
    ("How much water evaporated from the copper basin?", ["water:0"]),
    ("What was the copper vessel's measured volume change?", ["water:0"]),
    ("Which loss did the uncovered basin register?", ["water:0"]),
    ("What loss was recorded for the sealed control?", ["water:1"]),
    ("How much water did the closed comparison vessel lose?", ["water:1"]),
    ("What did the blank vessel register?", ["water:1"]),
    ("At what temperature was the laboratory maintained?", ["water:2"]),
    ("What ambient temperature is documented in the water study?", ["water:2"]),
    ("How long were sample bottles kept in storage?", ["water:3"]),
    ("Give the storage period from the water report.", ["water:3"]),
    ("How much of the north slope was under canopy?", ["forest:0"]),
    ("What percentage of the northern hillside had tree cover?", ["forest:0"]),
    ("How many alder seedlings were planted?", ["forest:1"]),
    ("What was the number of trees added in the stream restoration?", ["forest:1"]),
    ("How often did field staff return for repeat surveys?", ["forest:2"]),
    ("What was the time between forest observation visits?", ["forest:2"]),
    ("What average soil moisture did the forest team measure?", ["forest:3"]),
    ("What proportion of moisture was reported under the trees?", ["forest:3"]),
    ("How far did the morning tide rise at the gauge?", ["coastal:0"]),
    ("What increase in water level was observed near the pier?", ["coastal:0"]),
    ("What salinity was measured in the eastern inlet?", ["coastal:1"]),
    (
        "How salty was the water in the east channel, in parts per thousand?",
        ["coastal:1"],
    ),
    ("From which direction did the wind come at the coastal station?", ["coastal:2"]),
    ("What did the crew count during its shorebird survey?", ["coastal:3"]),
    ("How many oystercatchers were seen?", ["coastal:3"]),
    (
        "Compare water losses from the open basin and the sealed control.",
        ["water:0", "water:1"],
    ),
    (
        "What were the lab temperature and the coastal wind direction?",
        ["water:2", "coastal:2"],
    ),
    (
        "Summarize the restoration planting count and the coastal bird count.",
        ["forest:1", "coastal:3"],
    ),
    ("What price did the crew pay for the tide gauge?", []),
    ("What were the serial numbers of the moisture probes?", []),
    ("Which laboratory conducted isotope dating on the coastal sediments?", []),
    ("How many hawks were observed on the southern ridge?", []),
]


def write_corpus(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    for name, pages in SOURCES.items():
        with pymupdf.open() as pdf:
            for heading, anchor, summary in pages:
                page = pdf.new_page(width=610, height=790)
                page.insert_text((48, 48), heading, fontsize=16)
                page.insert_text((48, 78), summary.split(". ")[0] + ".", fontsize=10)
                page.insert_text((48, 98), f"The report states {anchor}.", fontsize=10)
                for index in range(9):
                    top = 118 + 64 * index
                    entry = (
                        f"Field note {index + 1}. {summary} The notebook preserves the sequence "
                        "of observations for the technical report and its supporting appendices."
                    )
                    assert (
                        page.insert_textbox(
                            pymupdf.Rect(48, top, 560, top + 60), entry, fontsize=10
                        )
                        >= 0
                    )
            pdf.save(directory / f"{name}.pdf", no_new_id=True)


def locate(db, workspace, ids):
    intervals = {}
    for name, document_id in ids.items():
        parsed = db.scalar(
            select(ParsedDocument).where(
                ParsedDocument.document_id == document_id,
                ParsedDocument.workspace_id == workspace,
            )
        )
        if parsed is None:
            raise ValueError(f"Missing parsed benchmark document {name}")
        elements = list(
            db.scalars(
                select(ParsedElement).where(
                    ParsedElement.parsed_document_id == parsed.id,
                )
            )
        )
        for index, (_, anchor, _) in enumerate(SOURCES[name]):
            locations = [
                (
                    document_id,
                    parsed.id,
                    element.reading_order,
                    element.source_text.index(anchor),
                    len(anchor),
                )
                for element in elements
                if anchor in element.source_text
            ]
            if len(locations) != 1:
                raise ValueError(
                    f"Expected one canonical gold interval for {name}:{index}"
                )
            intervals[f"{name}:{index}"] = locations[0]
    return intervals


def relevance(candidates, gold, intervals):
    matches = []
    for chunk in candidates:
        relevant = set()
        for key in gold:
            doc, version, ordinal, start, size = intervals[key]
            if (chunk.document_id, chunk.parsed_document_id) != (doc, version):
                continue
            points = {
                offset
                for part in chunk.source_segments
                if part["role"] == "primary"
                and part["parsed_element_ordinal"] == ordinal
                for offset in range(
                    max(start, part["element_text_start"]),
                    min(start + size, part["element_text_end"]),
                )
            }
            if len(points) * 2 >= size:
                relevant.add(key)
        matches.append(relevant)
    return matches


def metrics(matches, gold, k):
    if not gold:
        raise ValueError(
            "Unanswerable questions do not contribute to relevance metrics."
        )
    seen = set()
    gains = []
    for tags in matches[:k]:
        gains.append(bool(tags - seen))
        seen.update(tags)
    return {
        "recall": len(seen) / len(gold),
        "precision": sum(gains) / k,
        "mrr": next((1 / rank for rank, hit in enumerate(gains, 1) if hit), 0),
        "ndcg": (
            sum(hit / log2(rank + 1) for rank, hit in enumerate(gains, 1))
            / sum(1 / log2(rank + 1) for rank in range(1, min(k, len(gold)) + 1))
        ),
    }


def latency(values):
    ordered = sorted(values)
    return {
        "p50": round(median(ordered), 2),
        "p95": round(ordered[ceil(0.95 * len(ordered)) - 1], 2),
    }


def benchmark(db, settings, workspace, ids, k=8):
    if set(ids) != SOURCES.keys():
        raise ValueError("Provide each benchmark document ID.")
    with db.begin():
        intervals = locate(db, workspace, ids)
    engine = QueryEncoder(settings)
    engine.engine = provider(model_directory(), settings.embedding_cpu_threads)
    result = {}
    times = []
    try:
        for question, gold in QUESTIONS:
            vector, measurement = engine.encode(question)
            times.append(measurement)
            for strategy in ("fixed", "structure"):
                exact_set = None
                for mode in ("exact", "approximate"):
                    config = configure(
                        settings,
                        SearchRequest(
                            question=question,
                            strategy=strategy,
                            mode=mode,
                            retrieval_strategy="semantic",
                            top_k=k,
                        ),
                    )
                    with db.begin():
                        chunks, trace = retrieve(
                            db, workspace, config, list(ids.values()), vector
                        )
                    material = {item.chunk_id for item in chunks}
                    entry = result.setdefault(
                        f"{strategy}/{mode}",
                        {
                            "configuration": config.record(),
                            "configuration_hash": config.fingerprint,
                            "scores": [],
                            "latency": [],
                            "agreements": [],
                            "fallbacks": 0,
                        },
                    )
                    if gold:
                        entry["scores"].append(
                            metrics(relevance(chunks, gold, intervals), gold, k)
                        )
                    entry["latency"].append(trace["retrieval_ms"])
                    entry["fallbacks"] += trace["fallback_reason"] is not None
                    if mode == "exact":
                        exact_set = material
                    else:
                        entry["agreements"].append(
                            len(material & exact_set) / max(1, len(exact_set))
                        )
    finally:
        engine.close()
    return {
        "model": BGE.model,
        "revision": BGE.revision,
        "platform": platform.platform(),
        "top_k": k,
        "corpus_sha256": sha256(
            json.dumps(SOURCES, sort_keys=True).encode()
        ).hexdigest(),
        "questions_sha256": sha256(json.dumps(QUESTIONS).encode()).hexdigest(),
        "answerable": sum(bool(gold) for _, gold in QUESTIONS),
        "unanswerable": sum(not gold for _, gold in QUESTIONS),
        "query_embedding_ms": latency(
            [
                max(0, item["query_embedding_ms"] - item["query_model_load_ms"])
                for item in times
            ]
        ),
        "model_load_ms": max(item["query_model_load_ms"] for item in times),
        "experiments": {
            name: {
                "configuration": item["configuration"],
                "configuration_hash": item["configuration_hash"],
                "metrics": {
                    key: round(mean(row[key] for row in item["scores"]), 4)
                    for key in item["scores"][0]
                },
                "retrieval_ms": latency(item["latency"]),
                "fallbacks": item["fallbacks"],
                "exact_agreement": round(mean(item["agreements"]), 4)
                if item["agreements"]
                else None,
            }
            for name, item in result.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-corpus", type=Path)
    parser.add_argument("--workspace-id", type=UUID)
    parser.add_argument("--doc", nargs=2, action="append", metavar=("LABEL", "UUID"))
    parser.add_argument("--top-k", type=int, default=8)
    args = parser.parse_args()
    if args.write_corpus:
        write_corpus(args.write_corpus)
        return
    if not args.workspace_id or not args.doc:
        parser.error("Supply --workspace-id and one --doc entry for each fixture")
    settings = Settings()
    engine = create_database_engine(settings)
    try:
        with Session(engine) as db:
            report = benchmark(
                db,
                settings,
                args.workspace_id,
                {key: UUID(value) for key, value in args.doc},
                args.top_k,
            )
        print(json.dumps(report, indent=2, sort_keys=True))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
