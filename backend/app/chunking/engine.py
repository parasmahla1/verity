from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import groupby
from re import finditer
from uuid import uuid5

from app.chunking.tokenizer import ChunkTokenizer
from app.chunking.types import (
    Chunk,
    ChunkingConfig,
    ChunkingLimit,
    Element,
    ParsedInput,
    Quality,
    Role,
    Segment,
)
from app.embedding.profile import TOKENIZER

SEPARATOR = "\n\n"
TOKEN_BLOCK = 4096
CHUNK_MAX_CHARACTERS = 8192


def count(text: str) -> int:
    return ChunkTokenizer().count(text)


def sized_count(text: str, limit: int, tokens: ChunkTokenizer) -> int:
    return tokens.count(text) if len(text) <= CHUNK_MAX_CHARACTERS else limit + 1


def token_cuts(text: str, tokens: ChunkTokenizer) -> tuple[list[int], list[int]]:
    offsets, indices = [0], [0]
    tokens_before = 0
    for block_start in range(0, len(text), TOKEN_BLOCK):
        block = text[block_start : block_start + TOKEN_BLOCK]
        cuts = tokens.cuts(block)
        for character, index in cuts:
            if block_start + character > offsets[-1]:
                offsets.append(block_start + character)
                indices.append(tokens_before + index)
            else:
                indices[-1] = tokens_before + index
        tokens_before += cuts[-1][1] if cuts else 0
        if block_start + len(block) > offsets[-1]:
            offsets.append(block_start + len(block))
            indices.append(tokens_before)
    return offsets, indices


def windows(
    text: str, target: int, overlap: int, tokens: ChunkTokenizer, *, sentences: bool = False
) -> Iterator[tuple[int, int]]:
    """Yield overlapping, half-open code-point windows measured by the tokenizer."""
    if not text:
        return
    offsets, indices = token_cuts(text, tokens)
    content_budget = target - 2 if tokens.uses_bge else target
    sentence_ends = (
        [match.end() for match in finditer(r"(?:[.!?](?=\s|$)|[\u3002\uff01\uff1f]|\n)\s*", text)]
        if sentences
        else []
    )
    start = prior_end = 0
    while start < len(text):
        start_index = bisect_right(offsets, start) - 1
        candidate_index = max(
            start_index + 1,
            min(
                bisect_right(indices, indices[start_index] + content_budget) - 1,
                bisect_right(offsets, start + CHUNK_MAX_CHARACTERS) - 1,
            ),
        )
        end = offsets[candidate_index]
        while end > start + 1 and tokens.count(text[start:end]) > target:
            candidate_index -= 1
            end = offsets[candidate_index] if candidate_index > start_index else start + 1
        sentence_index = bisect_right(sentence_ends, end) - 1
        if sentence_index >= 0 and end < len(text):
            natural_end = sentence_ends[sentence_index]
            if (
                natural_end > prior_end
                and natural_end - start >= (end - start) // 2
                and tokens.count(text[start:natural_end]) <= target
            ):
                end = natural_end
        if end <= prior_end:
            start = prior_end
            continue
        yield start, end
        if end == len(text):
            break
        prior_end = end
        if overlap:
            end_index = bisect_right(offsets, end) - 1
            start = offsets[bisect_left(indices, indices[end_index] - overlap)]
            while start < end and tokens.count(text[start:end], special=False) > overlap:
                start = offsets[bisect_right(offsets, start)] if start < offsets[end_index] else end
        else:
            start = end
        if start <= offsets[start_index] or start >= end:
            start = end


@dataclass(frozen=True)
class Piece:
    text: str
    element: Element | None = None
    start: int = 0
    role: Role = "primary"

    def sub(self, start: int, end: int) -> "Piece":
        return replace(self, text=self.text[start:end], start=self.start + start)


def source(element: Element, start: int = 0, end: int | None = None) -> Piece:
    return Piece(element.text[start:end], element, start)


def join(pieces: Iterable[Piece], separator: str = SEPARATOR) -> list[Piece]:
    result: list[Piece] = []
    for piece in pieces:
        if result:
            result.append(Piece(separator, role="separator"))
        result.append(piece)
    return result


def segment(piece: Piece, offset: int) -> Segment:
    end = offset + len(piece.text)
    element = piece.element
    if element is None:
        return Segment(offset, end, "separator")
    left, right = piece.start, piece.start + len(piece.text)
    regions = tuple(
        replace(
            region,
            text_start=max(left, region.text_start),
            text_end=min(right, region.text_end),
            mapping=(
                region.mapping
                if left <= region.text_start and right >= region.text_end
                else "approximate"
            ),
        )
        for region in element.regions
        if region.text_start < right and region.text_end > left
    )
    # A region can identify a page even when other parts of the element lack coordinates.
    pages = element.pages
    covered_until = left
    unmatched = False
    for region in sorted(regions, key=lambda region: region.text_start):
        unmatched |= covered_until < region.text_start and bool(
            element.text[covered_until : region.text_start].strip()
        )
        covered_until = max(covered_until, region.text_end)
    unmatched |= bool(element.text[covered_until:right].strip())
    quality: Quality = "unavailable"
    if regions:
        quality = (
            "approximate"
            if unmatched or any(region.mapping == "approximate" for region in regions)
            else "exact"
        )
        if not unmatched:
            pages = tuple(sorted({region.page_number for region in regions}))
    return Segment(offset, end, piece.role, element.ordinal, left, right, pages, regions, quality)


class Output:
    def __init__(self, document: ParsedInput, config: ChunkingConfig, max_count: int) -> None:
        self.id = config.set_id(document.id)
        self.config = config
        self.tokens = ChunkTokenizer(config.tokenizer_name == TOKENIZER)
        self.max_count = max_count
        self.chunks: list[Chunk] = []

    def append(self, pieces: list[Piece], *, overlap: int = 0, table: dict | None = None) -> None:
        primary = [piece for piece in pieces if piece.role == "primary" and piece.element]
        if not primary:
            return
        text = "".join(piece.text for piece in pieces)
        tokens = self.tokens.count(text)
        if (
            not tokens
            or len(text) > CHUNK_MAX_CHARACTERS
            or tokens > self.config.max_chunk_tokens
            or len(self.chunks) >= self.max_count
        ):
            raise ChunkingLimit("Chunk output exceeds a configured limit.")
        offset = 0
        segments = []
        for piece in pieces:
            segments.append(segment(piece, offset))
            offset += len(piece.text)
        sections = list(dict.fromkeys(piece.element.section for piece in primary if piece.element))
        evidence = [part for part in segments if part.role == "primary"]
        qualities = {part.mapping_quality for part in evidence}
        quality: Quality = next(iter(qualities)) if len(qualities) == 1 else "approximate"
        ordinal = len(self.chunks) + 1
        digest = sha256(text.encode()).hexdigest()
        metadata = {"section_paths": sections, "overlap_tokens": overlap}
        if table is not None:
            metadata["table"] = table
        self.chunks.append(
            Chunk(
                uuid5(self.id, f"{ordinal}:{digest}"),
                ordinal,
                text,
                digest,
                tokens,
                tuple(sorted({page for part in evidence for page in part.page_numbers})),
                sections[0] if len(sections) == 1 else (),
                tuple(dict.fromkeys(piece.element.kind for piece in primary if piece.element)),
                tuple(segments),
                quality,
                metadata,
            )
        )


def ordered(document: ParsedInput) -> list[Element]:
    return sorted(
        (element for element in document.elements if element.text), key=lambda e: e.ordinal
    )


class FixedSizeChunker:
    def generate(
        self, document: ParsedInput, config: ChunkingConfig, max_count: int = 5000
    ) -> list[Chunk]:
        output = Output(document, config, max_count)
        pieces = join(source(element) for element in ordered(document))
        offsets = [0]
        for piece in pieces:
            offsets.append(offsets[-1] + len(piece.text))
        text = "".join(piece.text for piece in pieces)
        previous_end = 0
        for start, end in windows(
            text, config.target_chunk_tokens, config.overlap_tokens, output.tokens
        ):
            spans = [
                pieces[index].sub(
                    max(start - offsets[index], 0), min(end, offsets[index + 1]) - offsets[index]
                )
                for index in range(bisect_right(offsets, start) - 1, bisect_left(offsets, end))
            ]
            output.append(
                spans, overlap=output.tokens.count(text[start:previous_end], special=False)
            )
            previous_end = end
        return output.chunks


@dataclass(frozen=True)
class TableRow:
    index: int
    start: int
    end: int


def table_rows(element: Element) -> tuple[list[TableRow], list[TableRow]]:
    """Use row offsets only when the parser's cells reproduce the exact source text."""
    grouped = defaultdict(list)
    cells = element.metadata.get("cells")
    if not isinstance(cells, list) or len(cells) > 5000:
        return [], []
    for cell in cells:
        if (
            not isinstance(cell, dict)
            or not isinstance(cell.get("row_start"), int)
            or not isinstance(cell.get("column_start"), int)
            or not isinstance(cell.get("text"), str)
        ):
            return [], []
        grouped[cell["row_start"]].append(cell)
    rows, headers, texts = [], [], []
    start = 0
    for index, cells_in_row in sorted(grouped.items()):
        cells_in_row.sort(key=lambda cell: cell["column_start"])
        text = "\t".join(cell["text"] for cell in cells_in_row)
        row = TableRow(index, start, start + len(text))
        rows.append(row)
        if all(cell.get("column_header") is True for cell in cells_in_row):
            headers.append(row)
        texts.append(text)
        start = row.end + 1
    if "\n".join(texts) != element.text:
        return [], []
    return rows, headers


def emit_table(element: Element, output: Output) -> bool:
    rows, headers = table_rows(element)
    if not rows:
        return False
    config = output.config
    budget = config.max_chunk_tokens
    caption = element.metadata.get("caption")
    table = {
        "element_ordinal": element.ordinal,
        "caption": caption if isinstance(caption, str) else None,
        "row_count": element.metadata.get("rows", len(rows)),
        "column_count": element.metadata.get("columns"),
        "header_rows": [row.index for row in headers],
    }
    if sized_count(element.text, budget, output.tokens) <= budget:
        output.append([source(element)], table={**table, "rows": [row.index for row in rows]})
        return True
    i = 0
    while i < len(rows):
        # Include each source newline in one primary slice so source offsets remain complete.
        end = rows[i + 1].start if i + 1 < len(rows) else len(element.text)
        piece = source(element, rows[i].start, end)
        if not piece.text:
            break
        context = join(
            (
                replace(source(element, row.start, row.end), role="context")
                for row in headers
                if row.start < piece.start and row.start < row.end
            ),
            separator="\n",
        )
        prefix = [*context, Piece("\n", role="separator")] if context else []
        end_index = i
        prefix_text = "".join(part.text for part in prefix)
        if sized_count(piece.text, budget, output.tokens) <= budget:
            if sized_count(prefix_text + piece.text, budget, output.tokens) > budget:
                prefix = []
                prefix_text = ""
            while end_index + 1 < len(rows):
                following = end_index + 2
                stop = rows[following].start if following < len(rows) else len(element.text)
                combined = source(element, piece.start, stop)
                if sized_count(prefix_text + combined.text, budget, output.tokens) > budget:
                    break
                end_index += 1
                piece = combined
            output.append(
                [*prefix, piece],
                table={**table, "rows": [row.index for row in rows[i : end_index + 1]]},
            )
        else:
            emit_fragments(piece, output, table={**table, "rows": [rows[i].index]})
        i = end_index + 1
    return True


def emit_fragments(piece: Piece, output: Output, *, table: dict | None = None) -> None:
    config = output.config
    previous_end = 0
    for start, end in windows(
        piece.text,
        config.target_chunk_tokens,
        min(config.overlap_tokens, config.target_chunk_tokens // 2),
        output.tokens,
        sentences=table is None,
    ):
        output.append(
            [piece.sub(start, end)],
            overlap=output.tokens.count(piece.text[start:previous_end], special=False),
            table=table,
        )
        previous_end = end


def emit_section(elements: list[Element], output: Output) -> None:
    config = output.config
    heading = elements[0] if elements[0].kind in {"title", "heading"} else None
    group: list[Piece] = []
    overlap = 0

    def emit() -> None:
        pieces = join(group)
        if (
            config.include_heading_context
            and heading
            and heading != group[0].element
            and sized_count(
                heading.text + SEPARATOR + "".join(piece.text for piece in pieces),
                config.max_chunk_tokens,
                output.tokens,
            )
            <= config.max_chunk_tokens
        ):
            pieces = [
                replace(source(heading), role="context"),
                Piece(SEPARATOR, role="separator"),
                *pieces,
            ]
        output.append(pieces, overlap=overlap)

    for element in elements:
        piece = source(element)
        if (
            element.kind == "table"
            or sized_count(piece.text, config.max_chunk_tokens, output.tokens)
            > config.max_chunk_tokens
        ):
            if group:
                emit()
                group = []
                overlap = 0
            if element.kind != "table" or not emit_table(element, output):
                emit_fragments(piece, output)
            continue
        if group:
            current = SEPARATOR.join(part.text for part in group)
            combined = sized_count(
                current + SEPARATOR + piece.text, config.max_chunk_tokens, output.tokens
            )
            if combined > config.max_chunk_tokens or (
                combined > config.target_chunk_tokens
                and output.tokens.count(current) >= config.minimum_preferred_chunk_tokens
            ):
                emit()
                last = group[-1]
                overlap = output.tokens.count(last.text, special=False)
                if overlap <= min(config.overlap_tokens, config.target_chunk_tokens // 2) and (
                    sized_count(
                        last.text + SEPARATOR + piece.text,
                        config.target_chunk_tokens,
                        output.tokens,
                    )
                    <= config.target_chunk_tokens
                ):
                    group = [last]
                else:
                    group = []
                    overlap = 0
        group.append(piece)
    if group:
        emit()


class StructureAwareChunker:
    def generate(
        self, document: ParsedInput, config: ChunkingConfig, max_count: int = 5000
    ) -> list[Chunk]:
        output = Output(document, config, max_count)
        for _, section in groupby(ordered(document), key=lambda element: element.section):
            emit_section(list(section), output)
        return output.chunks


def generate(document: ParsedInput, config: ChunkingConfig, max_count: int = 5000) -> list[Chunk]:
    chunker = FixedSizeChunker() if config.strategy == "fixed" else StructureAwareChunker()
    return chunker.generate(document, config, max_count)
