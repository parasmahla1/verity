from pathlib import Path

from app.schemas.ingestion import (
    Box,
    Element,
    PageGeometry,
    ParsedResult,
    ParserConfig,
    Region,
    valid_box,
)
from app.services.ingestion.models import LAYOUT_REPO, MODEL_REVISIONS, TABLE_REPO
from app.services.ingestion.parser import IngestionError, PyMuPDFParser, validate_budget

LABELS = {
    "title": "title",
    "section_header": "heading",
    "paragraph": "paragraph",
    "text": "paragraph",
    "list_item": "list_item",
    "caption": "caption",
    "page_header": "header",
    "page_footer": "footer",
    "table": "table",
}


def table_content(item, document, max_characters: int) -> tuple[str, dict]:
    data = item.data
    if len(data.table_cells) > 5000:
        raise IngestionError("resource_limit")
    cells = []
    rows: dict[int, list[str]] = {}
    characters = 0
    for cell in sorted(
        data.table_cells, key=lambda c: (c.start_row_offset_idx, c.start_col_offset_idx)
    ):
        value = cell.text.replace("\x00", "\ufffd")
        characters += len(value)
        if characters > max_characters:
            raise IngestionError("resource_limit")
        rows.setdefault(cell.start_row_offset_idx, []).append(value)
        cells.append(
            {
                "text": value,
                "row_start": cell.start_row_offset_idx,
                "row_end": cell.end_row_offset_idx,
                "column_start": cell.start_col_offset_idx,
                "column_end": cell.end_col_offset_idx,
                "column_header": cell.column_header,
                "row_header": cell.row_header,
            }
        )
    body = "\n".join("\t".join(row) for row in rows.values())
    return body, {
        "rows": data.num_rows,
        "columns": data.num_cols,
        "cells": cells,
        "caption": item.caption_text(document)[:1000].replace("\x00", "\ufffd"),
    }


def source_box(part, document, pages: dict[int, PageGeometry]) -> Box | None:
    page = pages.get(part.page_no)
    layout_page = document.pages.get(part.page_no)
    if not page or not layout_page or not layout_page.size or page.rotation:
        return None
    # Matching dimensions alone cannot disambiguate a displaced crop.
    if page.crop_box != page.media_box or (
        abs(layout_page.size.width - page.width) > 0.1
        or abs(layout_page.size.height - page.height) > 0.1
    ):
        return None
    bounds = tuple(part.bbox.to_top_left_origin(layout_page.size.height).as_tuple())
    return bounds if valid_box(bounds, page.width, page.height) else None


def approximate_regions(
    provenance, document, pages: dict[int, PageGeometry], text: str, *, table: bool
) -> list[Region]:
    regions = []
    for part in provenance:
        # A table's synthesized text does not use Docling's original character offsets.
        start, end = (0, len(text)) if table and len(provenance) == 1 else part.charspan
        if table and len(provenance) != 1:
            continue
        bounds = source_box(part, document, pages)
        if bounds and 0 <= start < end <= len(text):
            regions.append(
                Region(
                    page_number=part.page_no,
                    bounding_box=bounds,
                    text_start=start,
                    text_end=end,
                    mapping="approximate",
                )
            )
    return regions


def table_source_blocks(item, document, pages, blocks):
    for part in item.prov:
        bounds = source_box(part, document, pages)
        for block in blocks.get(part.page_no, []):
            if bounds is not None:
                x0, y0, x1, y1 = bounds
                if not any(
                    region.bounding_box[2] > x0
                    and region.bounding_box[0] < x1
                    and region.bounding_box[3] > y0
                    and region.bounding_box[1] < y1
                    for region in block.source_regions
                ):
                    continue
            yield block


class DoclingParser:
    def __init__(self, artifacts: Path) -> None:
        self.artifacts = artifacts

    def parse(self, source: Path, config: ParserConfig) -> ParsedResult:
        layout = self.artifacts / LAYOUT_REPO.replace("/", "--")
        tables = self.artifacts / TABLE_REPO.replace("/", "--") / "model_artifacts/tableformer/fast"
        if config.model_revisions != MODEL_REVISIONS or not all(
            (directory / filename).is_file()
            for directory, names in (
                (layout, ("model.safetensors", "config.json", "preprocessor_config.json")),
                (tables, ("tableformer_fast.safetensors", "tm_config.json")),
            )
            for filename in names
        ):
            raise IngestionError("parser_unavailable")
        try:
            from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
            from docling.datamodel.base_models import ConversionStatus, InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption
            from docling_core.types.doc import TableItem, TextItem
        except ImportError:
            raise IngestionError("parser_unavailable") from None

        baseline = PyMuPDFParser().parse(source, config)
        options = PdfPipelineOptions(
            artifacts_path=self.artifacts,
            do_ocr=False,
            do_table_structure=True,
            enable_remote_services=False,
            accelerator_options=AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=2),
            document_timeout=config.timeout_seconds,
        )
        converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
        )
        converted = converter.convert(
            source,
            max_num_pages=config.max_pages,
            max_file_size=config.max_file_bytes,
            raises_on_error=False,
        )
        if converted.status != ConversionStatus.SUCCESS:
            raise IngestionError("parse_failed")
        document = converted.document
        pages = {page.page_number: page for page in baseline.pages}
        blocks: dict[int, list[Element]] = {}
        indexed = {}
        for block in baseline.elements:
            page = block.page_numbers[0]
            blocks.setdefault(page, []).append(block)
            key = (page, block.source_text)
            indexed[key] = None if key in indexed else block
        page_text = {
            page: "\n".join(block.source_text for block in page_blocks)
            for page, page_blocks in blocks.items()
        }

        elements = []
        sections: list[tuple[int, str]] = []
        mapped_pages = set()
        supplemental_blocks = set()
        characters = 0
        for item, _ in document.iterate_items():
            kind = LABELS.get(item.label.value, "unknown")
            metadata = {}
            table = isinstance(item, TableItem)
            if table:
                text, metadata = table_content(item, document, config.max_characters)
                if not text.strip():
                    for block in table_source_blocks(item, document, pages, blocks):
                        if id(block) not in supplemental_blocks:
                            block.metadata["supplemental_source"] = "pymupdf"
                            block.metadata["table_structure"] = "unavailable"
                            elements.append(block)
                            supplemental_blocks.add(id(block))
                            characters += len(block.source_text)
            elif isinstance(item, TextItem):
                text = item.text.replace("\x00", "\ufffd")
            else:
                continue
            if not text.strip():
                continue
            characters += len(text)
            if len(elements) >= config.max_elements or characters > config.max_characters:
                raise IngestionError("resource_limit")
            if kind in {"heading", "title"}:
                level = 0 if kind == "title" else min(max(getattr(item, "level", 1), 1), 15)
                sections = [(depth, heading) for depth, heading in sections if depth < level]
                sections.append((level, text[:256]))
            references = sorted({part.page_no for part in item.prov if part.page_no in pages})
            exact = indexed.get((references[0], text)) if len(references) == 1 else None
            if not table and exact is not None and page_text[references[0]].count(text) == 1:
                regions = exact.source_regions
            else:
                regions = approximate_regions(item.prov, document, pages, text, table=table)
            if not regions:
                metadata["source_mapping"] = "unavailable"
            mapped_pages.update(references)
            elements.append(
                Element(
                    element_type=kind,
                    source_text=text,
                    page_numbers=references,
                    source_regions=regions,
                    section_path=[heading for _, heading in sections],
                    metadata=metadata,
                )
            )

        if not elements:
            raise IngestionError("parse_failed")
        for block in baseline.elements:
            if block.page_numbers[0] not in mapped_pages and id(block) not in supplemental_blocks:
                block.metadata["supplemental_source"] = "pymupdf"
                elements.append(block)
        result = ParsedResult(pages=baseline.pages, elements=elements)
        validate_budget(result, config)
        return result
