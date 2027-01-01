"""Conservative checks over explicit quantities and single-sentence report templates."""

import re
from dataclasses import dataclass
from decimal import Decimal

VALUE = re.compile(
    r"(?<![\w.])(?:"
    r"(?P<date>\d{4}-\d{2}-\d{2})|"
    r"(?P<number>[+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?:[ \t]*(?P<unit>%|percent\b|milliseconds?\b|ms\b|seconds?\b|s\b|"
    r"minutes?\b|min\b|hours?\b|h\b|kilograms?\b|kg\b|grams?\b|g\b|"
    r"kilometers?\b|km\b|meters?\b|m\b))?"
    r")(?!\w)",
    re.IGNORECASE,
)
UNITS = {
    **dict.fromkeys(("ms", "millisecond"), ("time", Decimal(".001"))),
    **dict.fromkeys(("s", "second"), ("time", Decimal(1))),
    **dict.fromkeys(("min", "minute"), ("time", Decimal(60))),
    **dict.fromkeys(("h", "hour"), ("time", Decimal(3600))),
    **dict.fromkeys(("g", "gram"), ("mass", Decimal(1))),
    **dict.fromkeys(("kg", "kilogram"), ("mass", Decimal(1000))),
    **dict.fromkeys(("m", "meter"), ("distance", Decimal(1))),
    **dict.fromkeys(("km", "kilometer"), ("distance", Decimal(1000))),
}
METRIC = re.compile(r"\b(?:accuracy|precision|recall|success rate|error rate|f1)\b", re.I)
COMPARISON = re.compile(
    r"\b(?:more than|less than|at least|at most|higher than|lower than|"
    r"greater than|fewer than|exceeded|below|above|increased by|decreased by)\b|[<>]",
    re.I,
)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"])|\n+")
# Supported derivation grammar. Preserve and compare the metric and the stated evaluation scope.
REPORT = re.compile(
    r"^(.+?) (?:achieved|recorded|reported|reached|scored) (.+?) ([\w -]+?) on (.+?)[.!]?$",
    re.I,
)
COMPARE = re.compile(
    r"^(.+?) (outperformed|underperformed) (.+?) (?:in|on) ([\w -]+?) on (.+?)[.!]?$",
    re.I,
)


@dataclass(frozen=True)
class Quantity:
    dimension: str
    value: Decimal | str


def quantities(text: str) -> tuple[Quantity, ...]:
    result = []
    for match in VALUE.finditer(text):
        if match["date"]:
            result.append(Quantity("date", match["date"]))
            continue
        value = Decimal(match["number"].replace("\u2212", "-").replace(",", ""))
        raw = (match["unit"] or "").lower()
        unit = raw if raw in UNITS else raw.removesuffix("s")
        if raw in {"%", "percent"}:
            dimension, value = "fraction", value / 100
        elif unit in UNITS:
            dimension, scale = UNITS[unit]
            value *= scale
        elif METRIC.search(text) and "." in match["number"] and abs(value) <= 1:
            dimension = "fraction"
        else:
            dimension = "number"
        result.append(Quantity(dimension, value))
    return tuple(result)


def normalized(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .!?")


def template(text: str) -> str:
    return normalized(VALUE.sub(" <value> ", text))


def clauses(text: str):
    return (part.strip() for part in SENTENCE_END.split(text) if part.strip())


def compare(claim: str, premise: str) -> list[tuple[str, str | None]]:
    """Return a bounded quantitative decision and any same-scope source clause."""
    expected = quantities(claim)
    if not expected:
        return [("not_quantitative", None)]
    claim_template = template(claim)
    findings: list[tuple[str, str | None]] = []
    for part in clauses(premise):
        observed = quantities(part)
        if len(observed) != len(expected) or template(part) != claim_template:
            continue
        if expected == observed:
            findings.append(("quantities_match", part))
        elif len(expected) == 1 and not (COMPARISON.search(claim) or COMPARISON.search(part)):
            rule = (
                "same_scope_quantity_mismatch"
                if expected[0].dimension == observed[0].dimension
                else "unit_mismatch"
            )
            findings.append((rule, part))
    # A repeated number can refer to an unrelated entity, metric, or condition.
    return findings or [("quantities_unresolved", None)]


def combined_comparison(claim: str, passages: tuple[str, ...]) -> str | None:
    comparison = COMPARE.fullmatch(normalized(claim))
    if not comparison or len(passages) != 2:
        return None
    left, direction, right, metric, scope = comparison.groups()
    if left == right or metric not in {"accuracy", "precision", "recall", "f1", "success rate"}:
        return None
    observed = []
    for premise in passages:
        matches = []
        for part in clauses(premise):
            report = REPORT.fullmatch(normalized(part))
            if report and report[3] == metric and report[4] == scope:
                values = quantities(report[2] + " " + metric)
                if len(values) == 1 and isinstance(values[0].value, Decimal):
                    matches.append((report[1], values[0]))
        if len(matches) != 1:
            return None
        observed.extend(matches)
    values = dict(observed)
    if values.keys() != {left, right} or values[left].dimension != values[right].dimension:
        return None
    first, second = values[left].value, values[right].value
    if (direction == "outperformed" and first > second) or (
        direction == "underperformed" and first < second
    ):
        return "same_metric_scope_comparison"
    return None
