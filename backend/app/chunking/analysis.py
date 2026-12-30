from collections import Counter, defaultdict
from math import ceil
from statistics import mean, median

from app.chunking.types import Chunk, ParsedInput


def statistics(document: ParsedInput, chunks: list[Chunk], minimum: int) -> dict:
    tokens = sorted(chunk.token_count for chunk in chunks)
    overlaps = [chunk.metadata["overlap_tokens"] for chunk in chunks]
    intervals = defaultdict(list)
    for chunk in chunks:
        for part in chunk.source_segments:
            if part.role == "primary":
                intervals[part.parsed_element_ordinal].append(
                    (part.element_text_start, part.element_text_end)
                )
    covered = 0
    for spans in intervals.values():
        previous = 0
        for start, end in sorted(spans):
            covered += max(0, end - max(start, previous))
            previous = max(previous, end)
    eligible = sum(len(element.text) for element in document.elements)
    return {
        "chunk_count": len(chunks),
        "total_tokens": sum(tokens),
        "minimum_tokens": tokens[0] if tokens else 0,
        "maximum_tokens": tokens[-1] if tokens else 0,
        "mean_tokens": round(mean(tokens), 2) if tokens else 0,
        "median_tokens": median(tokens) if tokens else 0,
        "token_percentiles": {
            str(p): tokens[ceil(len(tokens) * p / 100) - 1] if tokens else 0
            for p in (10, 50, 90, 95)
        },
        "short_chunk_percent": (
            round(100 * sum(token < minimum for token in tokens) / len(tokens), 2) if tokens else 0
        ),
        "multi_page_chunks": sum(len(chunk.page_numbers) > 1 for chunk in chunks),
        "multi_section_chunks": sum(len(chunk.metadata["section_paths"]) > 1 for chunk in chunks),
        "table_chunks": sum("table" in chunk.element_types for chunk in chunks),
        "mapping_quality": dict(sorted(Counter(chunk.mapping_quality for chunk in chunks).items())),
        "overlapping_chunks": sum(value > 0 for value in overlaps),
        "mean_overlap_tokens": round(mean(overlaps), 2) if overlaps else 0,
        "max_overlap_tokens": max(overlaps, default=0),
        "repeated_context_segments": sum(
            part.role == "context" for chunk in chunks for part in chunk.source_segments
        ),
        "eligible_characters": eligible,
        "uncovered_characters": eligible - covered,
    }
