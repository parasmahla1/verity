from types import SimpleNamespace

import pytest

from app.services.research.citations import locate, quote_offsets


def test_offsets_use_unicode_code_points_and_reject_repeated_or_changed_text():
    text = "🌿 cafe\u0301\nresult"
    assert quote_offsets(text, "cafe\u0301\nresult") == (2, 14)
    assert quote_offsets(text, "café") is None
    assert quote_offsets("aaaa", "aa") is None
    assert quote_offsets(text, " ") is None


@pytest.mark.parametrize(
    ("box", "kind", "span", "precision"),
    [
        ([10, 10, 30, 30], "exact", (0, 5), "exact_passage"),
        ([10, 10, 30, 30], "exact", (1, 4), "approximate_region"),
        ([10, 10, 30, 30], "exact", None, "approximate_region"),
        ([10, 10, 30, 30], "approximate", (0, 5), "approximate_region"),
        ([10, 10, float("inf"), 30], "exact", (0, 5), "page_only"),
        ([-10, 10, 30, 30], "exact", (0, 5), "page_only"),
    ],
)
def test_geometry_precision_respects_source_mapping(box, kind, span, precision):
    segment = {
        "role": "primary",
        "chunk_text_start": 0,
        "chunk_text_end": 5,
        "parsed_element_ordinal": 1,
        "element_text_start": 0,
        "element_text_end": 5,
        "page_numbers": [1],
    }
    element = SimpleNamespace(
        source_text="café!",
        page_numbers=[1],
        source_regions=[
            {"page_number": 1, "bounding_box": box, "text_start": 0, "text_end": 5, "mapping": kind}
        ],
    )
    page = SimpleNamespace(width=50, height=60, rotation=0)
    found, locations = locate("café!", [segment], {1: element}, {1: page}, [1], 1, span)
    assert found == precision == locations[0].precision
    assert locations[0].page_number == 1


def test_missing_and_nonprimary_provenance_never_produce_geometry():
    assert locate("text", [], {}, {}, [], 1, (0, 4)) == ("unavailable", [])
    kind, locations = locate("heading", [{"role": "context"}], {}, {}, [2], 3, (0, 7))
    assert kind == "page_only"
    assert locations[0].page_number == 2 and not locations[0].regions
