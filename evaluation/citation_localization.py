"""Generate synthetic PDF geometry fixtures and score source localisation."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf
from app.schemas.ingestion import ParserConfig
from app.services.ingestion.parser import PyMuPDFParser
from app.services.research.citations import locate, quote_offsets

LAYOUTS = [
    (612, 792, 0, None),
    (830, 500, 90, (30, 35, 775, 445)),
    (570, 710, 180, (45, 50, 510, 645)),
    (430, 680, 270, (17, 25, 395, 625)),
]


def fixture(path: Path):
    with pymupdf.open() as pdf:
        for number, (width, height, rotation, crop) in enumerate(LAYOUTS, 1):
            page = pdf.new_page(width=width, height=height)
            if crop is not None:
                page.set_cropbox(pymupdf.Rect(crop))
            page.insert_text(
                (51, 90), f"Field report {number}: aperture 0.45 mm.", fontsize=12
            )
            page.insert_text(
                (51, 116),
                f"Trial {number} recorded two qualified observations.",
                fontsize=12,
            )
            page.insert_text((235, 200), "Control lot: cafe", fontsize=10)
            page.insert_text((51, 252), "Repeat marker", fontsize=11)
            page.insert_text((51, 280), "Repeat marker", fontsize=11)
            page.set_rotation(rotation)
        pdf.save(path, no_new_id=True)


def measured(path: Path):
    data = PyMuPDFParser().parse(
        path,
        ParserConfig(
            provider="pymupdf",
            max_pages=10,
            max_characters=10_000,
            max_elements=100,
            timeout_seconds=10,
            memory_mib=512,
            max_file_bytes=1024 * 1024,
        ),
    )
    elements = {n: element for n, element in enumerate(data.elements, 1)}
    pages = {page.page_number: page for page in data.pages}
    rows = []

    def score(name, parts, quotation, expected, expected_pages, expect_match):
        source = "\n\n".join(elements[part].source_text for part in parts)
        offset = 0
        segments = []
        for part in parts:
            element = elements[part]
            length = len(element.source_text)
            segments.append(
                {
                    "role": "primary",
                    "chunk_text_start": offset,
                    "chunk_text_end": offset + length,
                    "parsed_element_ordinal": part,
                    "element_text_start": 0,
                    "element_text_end": length,
                    "page_numbers": element.page_numbers,
                }
            )
            offset += length + 2
        span = quote_offsets(source, quotation)
        model_elements = {
            idx: SimpleNamespace(
                page_numbers=element.page_numbers,
                source_text=element.source_text,
                source_regions=[item.model_dump() for item in element.source_regions],
            )
            for idx, element in elements.items()
        }
        precision, found = locate(
            source, segments, model_elements, pages, expected_pages, len(pages), span
        )
        discovered = [page.page_number for page in found]
        rows.append(
            {
                "case": name,
                "precision": precision,
                "expected_precision": expected,
                "declared_pages": expected_pages,
                "located_pages": discovered,
                "quote_matched": span is not None,
                "expected_quote_match": expect_match,
                "checked": precision == expected
                and discovered == expected_pages
                and (span is not None) == expect_match,
            }
        )
        return found

    selected = [
        next(
            idx
            for idx, element in elements.items()
            if element.source_text.startswith(f"Field report {number}:")
        )
        for number in pages
    ]
    geometry = []
    for number, idx in enumerate(selected, 1):
        gold = elements[idx].source_text
        resolved = score(
            f"exact-rotation-{pages[number].rotation}",
            [idx],
            gold,
            "exact_passage",
            [number],
            True,
        )
        geometry.append({"text": gold, "page": resolved[0].model_dump()})
        score(
            f"partial-rotation-{pages[number].rotation}",
            [idx],
            "aperture",
            "approximate_region",
            [number],
            True,
        )
    multi = "\n\n".join(elements[idx].source_text for idx in selected[:2])
    score("multi-page", selected[:2], multi, "exact_passage", [1, 2], True)
    second_line = next(
        idx
        for idx, element in elements.items()
        if element.source_text.startswith("Trial 1 ")
    )
    multiline = "\n\n".join(
        elements[idx].source_text for idx in [selected[0], second_line]
    )
    score(
        "multi-line", [selected[0], second_line], multiline, "exact_passage", [1], True
    )
    score("absent", selected[:1], "missing quote", "approximate_region", [1], False)
    repeats = [
        idx for idx, item in elements.items() if item.source_text == "Repeat marker"
    ][:2]
    score("repeated", repeats, "Repeat marker", "approximate_region", [1], False)
    return {
        "cases": rows,
        "cases_passed": sum(row["checked"] for row in rows),
        "quote_matches": sum(row["quote_matched"] for row in rows),
        "page_matches": sum(
            row["declared_pages"] == row["located_pages"] for row in rows
        ),
        "geometry": geometry,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    path = args.directory / "evidence.pdf"
    fixture(path)
    result = measured(path)
    (args.directory / "localization.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(f"{result['cases_passed']}/{len(result['cases'])} localisation cases passed")
    if result["cases_passed"] != len(result["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
