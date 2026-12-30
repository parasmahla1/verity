"""Create a self-authored two-page research PDF for chunking comparisons."""

import argparse
from pathlib import Path

import pymupdf

SECTIONS = (
    (
        "1. Method",
        (
            "The researchers recorded sample mass before and after drying. Each specimen was "
            "measured three times with a calibrated scale. The median was recorded as the "
            "primary observation, and repeat measurements were retained in the lab notebook."
        ),
    ),
    (
        "2. Results",
        (
            "Mass decreased across all specimens after two hours. The largest change occurred "
            "in samples with greater exposed surface area. The observed pattern was consistent "
            "across separate sessions in rooms with similar temperature and humidity."
        ),
    ),
)


def write_fixture(path: Path) -> None:
    with pymupdf.open() as pdf:
        for heading, paragraph in SECTIONS:
            page = pdf.new_page(width=490, height=740)
            page.insert_text((50, 48), "Measurements of Drying Rates", fontsize=20)
            page.insert_text((50, 90), heading, fontsize=15)
            for index in range(12):
                y = 115 + index * 48
                page.insert_textbox(
                    pymupdf.Rect(50, y, 443, y + 44),
                    f"Experiment {index + 1}. {paragraph}",
                    fontsize=9,
                )
        pdf.save(path, no_new_id=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    write_fixture(parser.parse_args().output)
