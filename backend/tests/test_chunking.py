import random
from uuid import UUID, uuid4

import pytest

from app.chunking.analysis import statistics
from app.chunking.engine import count, generate
from app.chunking.types import ChunkingConfig, ChunkingLimit, Element, ParsedInput, Region

PARSED_ID = UUID("7eec4f99-f75c-45ea-8ae4-67c3791e27bd")


def config(strategy="fixed", **values):
    return ChunkingConfig.model_validate(
        {
            "strategy": strategy,
            "target_chunk_tokens": 32,
            "max_chunk_tokens": 32,
            "overlap_tokens": 8,
            "minimum_preferred_chunk_tokens": 12,
        }
        | values
    )


def document(*elements):
    return ParsedInput(PARSED_ID, elements)


def verify(source, chunks, settings):
    elements = {element.ordinal: element for element in source.elements}
    assert (
        statistics(source, chunks, settings.minimum_preferred_chunk_tokens)["uncovered_characters"]
        == 0
    )
    for ordinal, chunk in enumerate(chunks, 1):
        assert chunk.ordinal == ordinal
        assert 0 < chunk.token_count == count(chunk.text) <= settings.max_chunk_tokens
        position = 0
        for part in chunk.source_segments:
            assert part.chunk_text_start == position
            text = chunk.text[position : part.chunk_text_end]
            assert text
            position = part.chunk_text_end
            if part.role == "separator":
                assert part.parsed_element_ordinal is None and text.strip() == ""
            else:
                element = elements[part.parsed_element_ordinal]
                assert text == element.text[part.element_text_start : part.element_text_end]
        assert position == len(chunk.text)


@pytest.mark.parametrize("strategy", ["fixed", "structure"])
def test_empty_short_and_exact_size(strategy):
    settings = config(strategy)
    assert generate(document(), settings) == []
    for text in ("A short document.", " study" * 32):
        fixture = document(Element(1, text, pages=(1,)))
        chunks = generate(fixture, settings)
        assert len(chunks) == 1 and chunks[0].text == text
        verify(fixture, chunks, settings)


@pytest.mark.parametrize("strategy", ["fixed", "structure"])
@pytest.mark.parametrize("overlap", [0, 8, 29])
def test_unicode_multielement_overlap_and_limits(strategy, overlap):
    fixture = document(
        Element(2, "weather report data. " * 100, pages=(2,)),
        Element(1, "測定結果 🧪 हिंदी e\u0301 résumé. " * 70, pages=(1,)),
        Element(3, "unstructured" * 320, pages=(3,)),
    )
    settings = config(strategy, overlap_tokens=overlap)
    chunks = generate(fixture, settings)
    verify(fixture, chunks, settings)
    assert any(chunk.metadata["overlap_tokens"] > 0 for chunk in chunks) == bool(overlap)
    assert all(chunk.metadata["overlap_tokens"] <= overlap for chunk in chunks)
    assert chunks == generate(fixture, settings)
    with pytest.raises(ChunkingLimit):
        generate(fixture, settings, max_count=1)


def test_configuration_and_deterministic_ids():
    with pytest.raises(ValueError, match="overlap"):
        config(overlap_tokens=32)
    for options in ({"max_chunk_tokens": 31}, {"minimum_preferred_chunk_tokens": 33}):
        with pytest.raises(ValueError):
            config(**options)
    settings = config()
    text = " study" * 32
    fixture = document(Element(1, text), Element(2, text))
    original = generate(fixture, settings)
    assert len({chunk.id for chunk in original}) == len(original) > 1
    assert config().fingerprint == settings.fingerprint
    assert config("structure").fingerprint != settings.fingerprint
    replacement = generate(ParsedInput(uuid4(), fixture.elements), settings)
    adjusted = generate(fixture, config(overlap_tokens=0))
    assert not {chunk.id for chunk in original} & {chunk.id for chunk in replacement + adjusted}


def test_structure_keeps_short_sections_and_groups_pages():
    intro = ("Method",)
    nested = ("Method", "Sampling")
    fixture = document(
        Element(1, "Method", "heading", intro, (1,)),
        Element(2, "One set of samples.", "paragraph", intro, (1,)),
        Element(3, "Collected in July.", "list_item", intro, (2,)),
        Element(4, "Sampling", "heading", nested, (2,)),
        Element(5, "Figure 1. Sample distribution.", "caption", nested, (2,)),
        Element(6, "Results", "heading", ("Results",), (3,)),
        Element(7, "Unknown order", pages=(3,)),
    )
    fixed = generate(fixture, config())
    structured = generate(fixture, config("structure"))
    verify(fixture, fixed, config())
    verify(fixture, structured, config("structure"))
    assert structured[0].page_numbers == (1, 2)
    assert structured[0].element_types == ("heading", "paragraph", "list_item")
    assert [chunk.section_path for chunk in structured] == [intro, nested, ("Results",), ()]
    assert any(len(chunk.metadata["section_paths"]) > 1 for chunk in fixed)


def test_structure_context_is_optional_and_source_backed():
    section = ("Heading",)
    fixture = document(
        Element(1, "Heading", "heading", section),
        *(
            Element(index, "sample data from an independent trial " * 3, "paragraph", section)
            for index in range(2, 8)
        ),
    )
    settings = config("structure", include_heading_context=True)
    chunks = generate(fixture, settings)
    verify(fixture, chunks, settings)
    assert any(
        part.role == "context" and part.parsed_element_ordinal == 1
        for item in chunks
        for part in item.source_segments
    )


def table(rows, *, region=False):
    text = "\n".join("\t".join(row) for row in rows)
    return Element(
        1,
        text,
        "table",
        ("Data",),
        (2,),
        (
            Region(
                2, (0, 0, 400, 500), 0, len(text), "pdf_crop_top_left_unrotated_pt", "approximate"
            ),
        )
        if region
        else (),
        {
            "caption": "Measurement details",
            "cells": [
                {"row_start": r, "column_start": c, "text": value, "column_header": r == 0}
                for r, row in enumerate(rows)
                for c, value in enumerate(row)
            ],
        },
    )


def test_table_rows_headers_and_coarse_provenance():
    settings = config("structure")
    small = document(table([["Trial", "Value"], ["A", "1"]]))
    (chunk,) = generate(small, settings)
    assert chunk.metadata["table"]["rows"] == [0, 1]
    assert chunk.mapping_quality == "unavailable"
    fixture = document(
        table(
            [
                ["Trial", "Value"],
                *[[f"Experiment {i}", "recorded in the afternoon"] for i in range(12)],
            ],
            region=True,
        )
    )
    chunks = generate(fixture, settings)
    verify(fixture, chunks, settings)
    assert [row for item in chunks for row in item.metadata["table"]["rows"]] == list(range(13))
    assert any(part.role == "context" for item in chunks for part in item.source_segments)
    assert all(item.mapping_quality == "approximate" for item in chunks)
    assert chunks[-1].metadata["table"]["caption"] == "Measurement details"


def test_oversized_table_row_and_unknown_structure_have_complete_source():
    settings = config("structure")
    fixture = document(table([["Field", "Data"], ["A", "word " * 180], ["B", "3"]]))
    chunks = generate(fixture, settings)
    verify(fixture, chunks, settings)
    assert sum(item.metadata["table"]["rows"] == [1] for item in chunks) > 1
    unknown = document(Element(1, "retained\t plain table text" * 15, "table"))
    verify(unknown, generate(unknown, settings), settings)


def test_partial_region_is_downgraded_and_offsets_are_code_points():
    text = "🧪測定 " + "samples " * 50
    fixture = document(
        Element(
            1,
            text,
            "paragraph",
            (),
            (2, 3),
            (
                Region(2, (1, 2, 3, 4), 0, 3, "pdf_crop_top_left_unrotated_pt", "exact"),
                Region(3, (1, 2, 5, 8), 4, len(text), "pdf_crop_top_left_unrotated_pt", "exact"),
            ),
        )
    )
    chunks = generate(fixture, config(overlap_tokens=0))
    verify(fixture, chunks, config(overlap_tokens=0))
    assert chunks[0].source_segments[0].source_regions[0].mapping == "exact"
    assert chunks[0].page_numbers == (2, 3)
    assert chunks[-1].page_numbers == (3,)
    assert chunks[-1].source_segments[0].source_regions[0].mapping == "approximate"


def test_randomized_window_coverage():
    randomizer = random.Random(1965)
    alphabet = "aé測🧪\n. Ω\u0301"
    for _ in range(75):
        size = randomizer.randint(1, 500)
        budget = randomizer.randint(8, 60)
        fixture = document(Element(1, "".join(randomizer.choices(alphabet, k=size))))
        for strategy in ("fixed", "structure"):
            settings = config(
                strategy,
                target_chunk_tokens=budget,
                max_chunk_tokens=budget,
                overlap_tokens=randomizer.randrange(budget),
                minimum_preferred_chunk_tokens=budget // 2,
            )
            verify(fixture, generate(fixture, settings), settings)


@pytest.mark.parametrize("strategy", ["fixed", "structure"])
def test_long_repetitive_runs_are_bounded_without_losing_coverage(strategy):
    fixture = document(Element(1, "start " + "x" * 55_000 + " " * 24_000 + " end"))
    settings = config(strategy, target_chunk_tokens=480, max_chunk_tokens=480)
    chunks = generate(fixture, settings)
    verify(fixture, chunks, settings)
    assert len(chunks) > 1 and max(len(chunk.text) for chunk in chunks) <= 8192
