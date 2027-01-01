"""Self-authored paired technical reports and source-level evidence annotations."""

from dataclasses import dataclass
from pathlib import Path

import pymupdf

# Each report has five independently authored sections. Sentence order provides stable source
# labels; labels are never written into the PDFs. The paired reports intentionally share terms.
CORPUS = {
    "aqua-pilot": [
        (
            "Run conditions",
            "RQ-A17 opened at 21.5 kPa.",
            "The pilot used untreated basalt.",
        ),
        (
            "Sediment preparation",
            "Pilot sieve aperture was 0.45 mm.",
            "The crew discarded fines before drying.",
        ),
        (
            "Conductivity assay",
            "BCI meant brine conductivity index.",
            "The pilot used a four-point probe.",
        ),
        (
            "Cooling interval",
            "Pilot samples rested for 18 minutes.",
            "The first interval used a sealed vessel.",
        ),
        (
            "Rejected observations",
            "Sensor drift invalidated run A17-04.",
            "The backup log was never analysed.",
        ),
    ],
    "aqua-followup": [
        (
            "Run conditions",
            "RQ-A71 opened at 12.5 kPa.",
            "The follow-up used prewashed basalt.",
        ),
        (
            "Sediment preparation",
            "Follow-up sieve aperture was 0.54 mm.",
            "The crew dried fines before discarding.",
        ),
        (
            "Conductivity assay",
            "ACI meant apparent conductivity index.",
            "The follow-up used a two-point probe.",
        ),
        (
            "Cooling interval",
            "Follow-up samples rested for 81 minutes.",
            "The second interval used a vented vessel.",
        ),
        (
            "Rejected observations",
            "Air bubbles invalidated run A71-04.",
            "The backup log confirmed the interruption.",
        ),
    ],
    "marsh-east": [
        (
            "Microphone arrays",
            "The eastern array used unit AV-12.",
            "Its microphones were spaced 2.4 metres apart.",
        ),
        (
            "Recording eligibility",
            "Wind above 11 km/h triggered exclusion.",
            "Passing boats suppressed recording for ten minutes.",
        ),
        (
            "Bird calls",
            "The eastern count included 17 bittern calls.",
            "REI meant reed-edge index.",
        ),
        (
            "Clock comparison",
            "East timestamps used UTC plus one hour.",
            "The clock was checked against a manual chime.",
        ),
        (
            "Summary caution",
            "A broken cable biased the eastern station.",
            "The reed density estimate was exploratory.",
        ),
    ],
    "marsh-west": [
        (
            "Microphone arrays",
            "The western array used unit AV-21.",
            "Its microphones were spaced 4.2 metres apart.",
        ),
        (
            "Recording eligibility",
            "Wind above 19 km/h triggered exclusion.",
            "Passing boats suppressed recording for two minutes.",
        ),
        (
            "Bird calls",
            "The western count included 71 bittern calls.",
            "RDI meant reed-density index.",
        ),
        (
            "Clock comparison",
            "West timestamps used UTC plus two hours.",
            "The clock was checked against the pier beacon.",
        ),
        (
            "Summary caution",
            "A loose windscreen biased the western station.",
            "The reed density estimate was preregistered.",
        ),
    ],
    "archive-draft": [
        (
            "Packaging",
            "Draft firmware PF-31 required ceramic trays.",
            "The draft allowed foam after inspection.",
        ),
        (
            "Acceptance threshold",
            "The draft humidity limit was 38 percent.",
            "The draft used a twelve-hour conditioning cycle.",
        ),
        (
            "Mass calibration",
            "A 75 g reference calibrated the draft balance.",
            "The certificate listed code CT-09.",
        ),
        (
            "Custody records",
            "Draft seals were counted every six hours.",
            "Operators reported discrepancies to the librarian.",
        ),
        (
            "Revision note",
            "The draft omitted the return inspection entirely.",
            "A trial run used hand-written shelf cards.",
        ),
    ],
    "archive-approved": [
        (
            "Packaging",
            "Approved firmware PF-13 required steel trays.",
            "The approved procedure prohibited foam.",
        ),
        (
            "Acceptance threshold",
            "The approved humidity limit was 83 percent.",
            "The approved procedure used a two-hour conditioning cycle.",
        ),
        (
            "Mass calibration",
            "A 57 g reference calibrated the approved balance.",
            "The certificate listed code CT-90.",
        ),
        (
            "Custody records",
            "Approved seals were counted every four hours.",
            "Operators reported discrepancies to the conservator.",
        ),
        (
            "Revision note",
            "The approved procedure required a return inspection.",
            "Release staff recorded shelf positions electronically.",
        ),
    ],
}

NOTES = {
    "aqua": (
        (
            "The fluid circuit operated in measured stages. Operators waited for stable readings "
            "before copying the instrument display, and distinguished initial observations from copies "
            "made during reconciliation. A flat reading at the drain was treated as a maintenance "
            "indicator. When the basin was switched to its auxiliary channel, staff entered the "
            "change in the margin and retained the original sequence."
        ),
        (
            "The technical notes distinguish clean glassware, dry sediment, salt transport, reused "
            "fixtures, sample residence time and the condition of the mesh. The report preserves both "
            "the instrument's observation and the crew's interpretation. References to the other run "
            "record the order of work and should be read together with the edition label."
        ),
    ),
    "marsh": (
        (
            "At each station the warden checked the line, listened to the live monitor and copied the "
            "instrument record into the survey notebook. Wind, boats, other birds and distant speech "
            "are potential confounds. The team split the survey into listening blocks, with a brief "
            "review of microphone handling and clock alignment before the next block."
        ),
        (
            "The comparison considered reed width, call density, serial markings, channel delay and "
            "station access. Quiet intervals and periods of interference are retained in the ledger. "
            "The companion station used the same heading layout to simplify review. Edition and "
            "station names are essential when using a recorded value."
        ),
    ),
    "archive": (
        (
            "Staff documented each inspection, the balance reading and the condition of the trays "
            "before the collection moved. The storage log tracks firmware, humidity, seal handling, "
            "shelf location and the preparation of reference weights. Duplicate copies record the "
            "order of observations and allow the review committee to audit changes across editions."
        ),
        (
            "One workstation alone was insufficient for reconciliation. A second operator read the "
            "register while the first checked the label. The committee uses separate records for "
            "training stipulations and approved practice. Notes copied from the other edition "
            "describe alternatives and do not set the equipment's binding limits."
        ),
    ),
}


@dataclass(frozen=True)
class Question:
    identifier: str
    split: str
    category: str
    question: str
    expected: str
    gold: tuple[str, ...]

    @property
    def answerable(self) -> bool:
        return bool(self.gold)


# Free-form questions, concise expected answers, and pairs of stable report/section/passage IDs.
# The development group is declared before evaluation and is the only group used for selection.
ROWS = [
    (
        "dev",
        "identifier",
        "What starting pressure belongs to RQ-A17?",
        "21.5 kPa",
        "aqua-pilot:0:0",
    ),
    (
        "dev",
        "identifier",
        "Which trays are mandated under PF-13?",
        "Steel",
        "archive-approved:0:0",
    ),
    (
        "dev",
        "paraphrase",
        "Was the rock rinsed before the original trial?",
        "No, untreated basalt",
        "aqua-pilot:0:1",
    ),
    (
        "dev",
        "paraphrase",
        "How long did the later samples sit before the next operation?",
        "81 minutes",
        "aqua-followup:3:0",
    ),
    (
        "dev",
        "acronym",
        "What does the original procedure's BCI stand for?",
        "Brine conductivity index",
        "aqua-pilot:2:0",
    ),
    (
        "dev",
        "numeric",
        "What wetness ceiling was allowed in the draft procedure?",
        "38 percent",
        "archive-draft:1:0",
    ),
    (
        "dev",
        "near_duplicate",
        "Which bird-call count was reported at the eastern station?",
        "17 bittern calls",
        "marsh-east:2:0",
    ),
    (
        "dev",
        "cross_document",
        "What microphone spacing did each station use?",
        "East 2.4 m and west 4.2 m",
        "marsh-east:0:1,marsh-west:0:1",
    ),
    (
        "dev",
        "multi_evidence",
        "Describe both the chamber and the rest interval for the pilot.",
        "Sealed vessel, 18 minutes",
        "aqua-pilot:3:0,aqua-pilot:3:1",
    ),
    (
        "dev",
        "conflict",
        "Which firmware revision required steel and which required ceramic?",
        "PF-13 steel and PF-31 ceramic",
        "archive-draft:0:0,archive-approved:0:0",
    ),
    (
        "dev",
        "paraphrase",
        "Who should hear about missing seals under the approved process?",
        "The conservator",
        "archive-approved:3:1",
    ),
    (
        "dev",
        "near_duplicate",
        "What fault biased the western recording station?",
        "Loose windscreen",
        "marsh-west:4:0",
    ),
    ("dev", "unanswerable", "What supplier manufactured the ceramic trays?", "", ""),
    ("dev", "unanswerable", "What frequency range was measured by AV-12?", "", ""),
    (
        "heldout",
        "identifier",
        "What pressure is recorded under RQ-A71?",
        "12.5 kPa",
        "aqua-followup:0:0",
    ),
    (
        "heldout",
        "near_duplicate",
        "Did the follow-up use the original unwashed material?",
        "No, prewashed basalt",
        "aqua-followup:0:1",
    ),
    (
        "heldout",
        "numeric",
        "What was the aperture of the pilot's sieve?",
        "0.45 mm",
        "aqua-pilot:1:0",
    ),
    (
        "heldout",
        "process",
        "In the first trial, were the finest particles discarded first or dried first?",
        "Discarded first",
        "aqua-pilot:1:1",
    ),
    (
        "heldout",
        "numeric",
        "How wide were the openings in the second trial's mesh?",
        "0.54 mm",
        "aqua-followup:1:0",
    ),
    (
        "heldout",
        "process",
        "What was done with fines before disposal in the follow-up?",
        "Dried",
        "aqua-followup:1:1",
    ),
    (
        "heldout",
        "identifier",
        "What caused the loss of A17-04?",
        "Sensor drift",
        "aqua-pilot:4:0",
    ),
    (
        "heldout",
        "identifier",
        "Why was A71-04 excluded?",
        "Air bubbles",
        "aqua-followup:4:0",
    ),
    (
        "heldout",
        "acronym",
        "What quantity did ACI denote in the later assay?",
        "Apparent conductivity index",
        "aqua-followup:2:0",
    ),
    (
        "heldout",
        "cross_document",
        "Compare the contact counts of the conductivity probes.",
        "Four-point pilot, two-point follow-up",
        "aqua-pilot:2:1,aqua-followup:2:1",
    ),
    (
        "heldout",
        "paraphrase",
        "Was pressure allowed to escape from the second vessel?",
        "It was vented",
        "aqua-followup:3:1",
    ),
    (
        "heldout",
        "conflict",
        "What remained unexamined in the pilot but corroborated the later interruption?",
        "Backup log",
        "aqua-pilot:4:1,aqua-followup:4:1",
    ),
    (
        "heldout",
        "identifier",
        "Which part number identifies the east microphone array?",
        "AV-12",
        "marsh-east:0:0",
    ),
    (
        "heldout",
        "identifier",
        "Where was AV-21 installed?",
        "Western station",
        "marsh-west:0:0",
    ),
    (
        "heldout",
        "numeric",
        "Above what wind speed did the east station throw out recordings?",
        "11 km/h",
        "marsh-east:1:0",
    ),
    (
        "heldout",
        "numeric",
        "What was the higher wind exclusion threshold at the western station?",
        "19 km/h",
        "marsh-west:1:0",
    ),
    (
        "heldout",
        "comparison",
        "How long did boat traffic stop each station's recordings?",
        "East ten minutes, west two minutes",
        "marsh-east:1:1,marsh-west:1:1",
    ),
    (
        "heldout",
        "near_duplicate",
        "How many bittern calls were tallied in the west report?",
        "71",
        "marsh-west:2:0",
    ),
    (
        "heldout",
        "acronym",
        "What does REI measure?",
        "Reed-edge index",
        "marsh-east:2:1",
    ),
    (
        "heldout",
        "acronym",
        "What does RDI stand for in the west survey?",
        "Reed-density index",
        "marsh-west:2:1",
    ),
    (
        "heldout",
        "cross_document",
        "Compare the time offsets at the two stations.",
        "East UTC+1 and west UTC+2",
        "marsh-east:3:0,marsh-west:3:0",
    ),
    (
        "heldout",
        "process",
        "What external reference set the west station's clock?",
        "Pier beacon",
        "marsh-west:3:1",
    ),
    (
        "heldout",
        "conflict",
        "Which station's reed measurement was exploratory and which had been preregistered?",
        "East exploratory, west preregistered",
        "marsh-east:4:1,marsh-west:4:1",
    ),
    (
        "heldout",
        "paraphrase",
        "What equipment damage made the eastern readings unreliable?",
        "Broken cable",
        "marsh-east:4:0",
    ),
    (
        "heldout",
        "comparison",
        "In which edition was foam permitted and under what condition?",
        "Draft, after inspection",
        "archive-draft:0:1",
    ),
    (
        "heldout",
        "paraphrase",
        "Which procedure expressly ruled out foam packing?",
        "Approved",
        "archive-approved:0:1",
    ),
    (
        "heldout",
        "numeric",
        "What relative humidity limit did the approved instructions impose?",
        "83 percent",
        "archive-approved:1:0",
    ),
    (
        "heldout",
        "cross_document",
        "How did the conditioning duration change between editions?",
        "Twelve hours in draft, two hours approved",
        "archive-draft:1:1,archive-approved:1:1",
    ),
    (
        "heldout",
        "numeric",
        "How heavy was the reference for the draft scale?",
        "75 g",
        "archive-draft:2:0",
    ),
    (
        "heldout",
        "identifier",
        "What record code was on the certificate for the approved balance?",
        "CT-90",
        "archive-approved:2:1",
    ),
    (
        "heldout",
        "identifier",
        "Which balance certificate lists CT-09?",
        "Draft",
        "archive-draft:2:1",
    ),
    (
        "heldout",
        "multi_evidence",
        "Give both the mass standard and certificate code for the approved procedure.",
        "57 g, CT-90",
        "archive-approved:2:0,archive-approved:2:1",
    ),
    (
        "heldout",
        "numeric",
        "How often would seals be counted under the final rules?",
        "Every four hours",
        "archive-approved:3:0",
    ),
    (
        "heldout",
        "comparison",
        "Who received reports about discrepancies under each edition?",
        "Draft librarian, approved conservator",
        "archive-draft:3:1,archive-approved:3:1",
    ),
    (
        "heldout",
        "conflict",
        "Which edition required a check when items came back?",
        "Approved requires one; draft omitted it",
        "archive-draft:4:0,archive-approved:4:0",
    ),
    (
        "heldout",
        "near_duplicate",
        "What record medium did the draft trial use to track positions?",
        "Hand-written shelf cards",
        "archive-draft:4:1",
    ),
    (
        "heldout",
        "unanswerable",
        "What was the annual maintenance cost of the pier beacon?",
        "",
        "",
    ),
    (
        "heldout",
        "unanswerable",
        "Who manufactured the pressure sensor for RQ-A71?",
        "",
        "",
    ),
    ("heldout", "unanswerable", "What price was paid for firmware PF-13?", "", ""),
    (
        "heldout",
        "unanswerable",
        "Which marsh station recorded the first cuckoo call?",
        "",
        "",
    ),
]

QUESTIONS = [
    Question(
        f"V{number:02}",
        split,
        category,
        question,
        expected,
        tuple(gold.split(",")) if gold else (),
    )
    for number, (split, category, question, expected, gold) in enumerate(ROWS, 1)
]


def anchors(report):
    for section, (_, *passages) in enumerate(CORPUS[report]):
        for part, passage in enumerate(passages):
            yield f"{report}:{section}:{part}", passage


def write_corpus(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    for report, sections in CORPUS.items():
        group = report.split("-")[0]
        contrast = min(key for key in CORPUS if key.startswith(group) and key != report)
        with pymupdf.open() as pdf:
            for index, (heading, first, second) in enumerate(sections):
                page = pdf.new_page(width=610, height=790)
                page.insert_text(
                    (48, 48), report.replace("-", " ").title(), fontsize=17
                )
                page.insert_text((48, 87), heading, fontsize=14)
                page.insert_text((48, 115), first, fontsize=10)
                page.insert_text((48, 135), second, fontsize=10)
                procedure, caveat = NOTES[group]
                entries = [
                    procedure,
                    f"Cross-reference {contrast}. {caveat}",
                    f"Review note for {heading.lower()}. {procedure}",
                    f"Record of qualifications. {caveat}",
                ]
                for offset, paragraph in enumerate(entries):
                    top = 165 + offset * 130
                    assert (
                        page.insert_textbox(
                            pymupdf.Rect(48, top, 558, top + 125),
                            paragraph,
                            fontsize=10,
                        )
                        >= 0
                    )
            pdf.save(directory / f"{report}.pdf", no_new_id=True)
