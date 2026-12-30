"""Compare chunk preparation for a single parsed snapshot without exposing its text."""

import argparse
import json
from time import perf_counter
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.chunking.analysis import statistics
from app.chunking.engine import generate
from app.chunking.tokenizer import TokenizerUnavailable
from app.chunking.types import STRATEGIES, ChunkingConfig, ChunkingLimit
from app.core.config import Settings
from app.db.session import create_database_engine
from app.models.documents import Document, StorageStatus
from app.models.ingestion import ParsedDocument
from app.services.chunking.jobs import defaults
from app.services.chunking.runner import load_source


def compare(
    db: Session,
    workspace_id: UUID,
    document_id: UUID,
    settings: Settings,
    overrides: dict | None = None,
) -> dict | None:
    with db.begin():
        parsed = db.scalar(
            select(ParsedDocument)
            .join(
                Document,
                and_(
                    Document.id == ParsedDocument.document_id,
                    Document.workspace_id == ParsedDocument.workspace_id,
                ),
            )
            .where(
                ParsedDocument.workspace_id == workspace_id,
                ParsedDocument.document_id == document_id,
                Document.storage_status == StorageStatus.UPLOADED,
            )
        )
        if parsed is None:
            return None
        document = load_source(db, workspace_id, document_id, parsed.id, settings)
        if document is None:
            return None
        report = {
            "parsed_document_id": str(parsed.id),
            "representation_version": parsed.representation_version,
            "source_content_hash": parsed.source_content_hash,
            "parser": {"name": parsed.parser_name, "library_version": parsed.parser_version},
            "strategies": {},
        }

    for strategy in STRATEGIES:
        base = defaults(settings, strategy).model_dump()
        values = base | (overrides or {}) | {"strategy": strategy}
        if strategy == "fixed":
            values["include_heading_context"] = False
        config = ChunkingConfig.model_validate(values)
        start = perf_counter()
        chunks = generate(document, config, settings.chunk_max_count)
        metrics = statistics(document, chunks, config.minimum_preferred_chunk_tokens)
        report["strategies"][strategy] = {
            "configuration": config.model_dump(mode="json"),
            "configuration_hash": config.fingerprint,
            "execution_ms": round((perf_counter() - start) * 1000, 2),
            **metrics,
        }
    return report


def human(report: dict) -> str:
    lines = [
        f"Parsed representation {report['parsed_document_id']}",
        "Strategy       Chunks   Mean tokens   Max tokens   Uncovered characters",
    ]
    for name, values in report["strategies"].items():
        lines.append(
            f"{name:13} {values['chunk_count']:7} {values['mean_tokens']:13} "
            f"{values['maximum_tokens']:12} {values['uncovered_characters']:22}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True, type=UUID)
    parser.add_argument("--document-id", required=True, type=UUID)
    parser.add_argument("--compare", action="store_true", required=True)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    for name in (
        "target_chunk_tokens",
        "max_chunk_tokens",
        "overlap_tokens",
        "minimum_preferred_chunk_tokens",
    ):
        parser.add_argument("--" + name.replace("_", "-"), type=int)
    parser.add_argument(
        "--include-heading-context", action=argparse.BooleanOptionalAction, default=None
    )
    args = parser.parse_args()
    overrides = {
        key: value
        for key, value in vars(args).items()
        if key.endswith("_tokens") and value is not None
    }
    if args.include_heading_context is not None:
        overrides["include_heading_context"] = args.include_heading_context
    settings = Settings()
    engine = create_database_engine(settings)
    try:
        with Session(engine) as db:
            report = compare(db, args.workspace_id, args.document_id, settings, overrides)
    except (ChunkingLimit, TokenizerUnavailable, ValidationError):
        parser.exit(1, "Chunk comparison exceeded a limit or has invalid local configuration.\n")
    finally:
        engine.dispose()
    if report is None:
        parser.exit(1, "No uploaded parsed representation exists for the supplied IDs.\n")
    print(json.dumps(report, indent=2, sort_keys=True) if args.format == "json" else human(report))


if __name__ == "__main__":
    main()
