import os
from pathlib import Path
from uuid import uuid4

import pymupdf
import pytest

from app.schemas.ingestion import ParsedResult, ParserConfig
from app.services.ingestion.jobs import Claim
from app.services.ingestion.models import MODEL_REVISIONS
from app.services.ingestion.parser import IngestionError, PyMuPDFParser
from app.services.ingestion.runner import parse_isolated


def fixture_pdf(path: Path) -> Path:
    with pymupdf.open() as pdf:
        first = pdf.new_page(width=420, height=600)
        first.insert_text((55, 60), "Verity research report", fontsize=24)
        first.insert_text((55, 120), "Résumé and results\nA second evidence line", fontsize=11)
        first.insert_text((245, 120), "Right column findings", fontsize=11)
        first.insert_text((55, 165), "1. An ordered item", fontsize=11)
        second = pdf.new_page(width=420, height=650)
        second.insert_text((103, 115), "Rotated page source", fontsize=11)
        second.set_cropbox(pymupdf.Rect(50, 25, 380, 550))
        second.set_rotation(90)
        pdf.save(path)
    return path


def config(**overrides) -> ParserConfig:
    return ParserConfig(
        **(
            dict(
                provider="pymupdf",
                max_pages=10,
                max_characters=10000,
                max_elements=100,
                timeout_seconds=10,
                memory_mib=1024,
                max_file_bytes=1024 * 1024,
            )
            | overrides
        )
    )


def test_pymupdf_geometry_offsets_and_order(tmp_path):
    path = fixture_pdf(tmp_path / "document.pdf")
    result = PyMuPDFParser().parse(path, config())
    assert [page.page_number for page in result.pages] == [1, 2]
    assert result.pages[1].rotation == 90
    assert result.pages[1].crop_box == (50, 25, 380, 550)
    assert (result.pages[1].width, result.pages[1].height) == (330, 525)
    texts = [item.source_text for item in result.elements]
    assert any("Résumé" in value for value in texts)
    assert any("Right column" in value for value in texts)
    assert texts[0] == "Verity research report"
    with pymupdf.open(path) as original:
        for element in result.elements:
            for region in element.source_regions:
                page = original[region.page_number - 1]
                expected = element.source_text[region.text_start : region.text_end].strip()
                extracted = page.get_textbox(pymupdf.Rect(region.bounding_box)).strip()
                assert expected in extracted
    assert ParsedResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"max_pages": 1}, "resource_limit"),
        ({"max_elements": 1}, "resource_limit"),
        ({"max_characters": 3}, "resource_limit"),
    ],
)
def test_bounds(tmp_path, options, code):
    with pytest.raises(IngestionError) as error:
        PyMuPDFParser().parse(fixture_pdf(tmp_path / "document.pdf"), config(**options))
    assert error.value.code == code


@pytest.mark.parametrize("kind", ["encrypted_pdf", "ocr_required", "invalid_pdf"])
def test_unsupported_pdf(tmp_path, kind):
    path = tmp_path / "document.pdf"
    if kind == "invalid_pdf":
        path.write_bytes(b"%PDF-1.7\nbroken")
    else:
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            if kind == "encrypted_pdf":
                page.insert_text((50, 50), "Private")
                pdf.save(
                    path,
                    encryption=pymupdf.PDF_ENCRYPT_AES_256,
                    user_pw="test-pass",
                    owner_pw="owner",
                )
            else:
                pix = pymupdf.Pixmap(pymupdf.csRGB, 2, 2, bytes([0, 0, 0] * 4), False)
                page.insert_image(pymupdf.Rect(0, 0, 100, 100), pixmap=pix)
                pdf.save(path)
    with pytest.raises(IngestionError) as error:
        PyMuPDFParser().parse(path, config())
    assert error.value.code == kind


def claim(parser, version):
    return Claim(uuid4(), uuid4(), uuid4(), uuid4(), "test-key", 100, "0" * 64, version, parser, 1)


def test_child_parser(tmp_path, settings):
    path = fixture_pdf(tmp_path / "document.pdf")
    result = parse_isolated(path, tmp_path / "output.json", claim(config(), "2.3"), settings)
    assert len(result.pages) == 2


@pytest.mark.docling
def test_model_backed_docling_layout(tmp_path, settings):
    if not (assets := os.getenv("VERITY_TEST_DOCLING_MODELS")):
        pytest.skip("Set VERITY_TEST_DOCLING_MODELS to preinstalled Docling model files")
    path = tmp_path / "structured.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 55), "Quarterly Research Summary", fontsize=24)
        page.insert_text((60, 100), "1. Review of Results", fontsize=17)
        page.insert_text(
            (60, 125), "Results for the three experiments are summarized below.", fontsize=11
        )
        for row in range(5):
            y = 160 + row * 25
            page.draw_line((60, y), (420, y))
        for column in range(4):
            x = 60 + column * 120
            page.draw_line((x, 160), (x, 260))
        for row, cells in enumerate(
            (
                ("Trial", "Month", "Score"),
                ("One", "May", "24"),
                ("Two", "June", "37"),
                ("Three", "July", "48"),
            )
        ):
            for column, text in enumerate(cells):
                page.insert_text((65 + column * 120, 177 + row * 25), text, fontsize=11)
        pdf.save(path)
    parser = config(
        provider="docling", model_revisions=MODEL_REVISIONS, timeout_seconds=60, memory_mib=6144
    )
    result = parse_isolated(
        path,
        tmp_path / "output.json",
        claim(parser, "2.159.2"),
        settings.model_copy(update={"docling_artifacts_path": Path(assets)}),
    )
    assert len(result.pages) == 1
    assert any(item.element_type in {"title", "heading"} for item in result.elements)
    tables = [item for item in result.elements if item.element_type == "table"]
    assert tables and any(
        "Trial" in table.source_text and table.metadata["cells"] for table in tables
    )
    assert any(
        region.mapping == "approximate" and region.text_end == len(table.source_text)
        for table in tables
        for region in table.source_regions
    )
