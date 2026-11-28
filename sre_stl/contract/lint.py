"""The contract linter: checks the method was applied completely (DESIGN §4.3).

It can't tell whether a contract is right, only whether every field the method
asks for is there. Rules follow METHOD_GUIDE.md: each requirement names its
premises; each premise has a card with every field filled in, blind spots
included; guards are past-time so they can be monitored online.
"""

import re
from dataclasses import dataclass

from sre_stl.contract.load import LoadedContract, fill
from sre_stl.stl.engine import parse_check

CARD_FIELDS = [
    "Premise",
    "Diagnostic",
    "Detection delay",
    "Blind spots",
    "Entry into enforcement",
    "On alarm",
    "Diagnostic unavailable",
    "Claimable in transition",
    "Evidence",
]
FUTURE_OPS = {"eventually", "always", "until", "unless", "next", "F", "G", "U"}
KEYWORDS = FUTURE_OPS | {"once", "historically", "since", "prev", "and", "or", "not", "implies", "abs", "O", "H", "S"}


@dataclass
class Finding:
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.where}: {self.message}"


def card_sections(cards_text: str) -> dict[str, dict[str, str]]:
    """Parse PREMISE_CARDS.md: '## P1 ...' headings, each with a | Field | Value | table."""
    sections: dict[str, dict[str, str]] = {}
    current = None
    for line in cards_text.splitlines():
        head = re.match(r"^##\s+(P\d+)\b", line)
        if head:
            current = head.group(1)
            sections[current] = {}
            continue
        if current and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and cells[0] not in ("Field", "") and not set(cells[0]) <= {"-", ":"}:
                sections[current][cells[0]] = cells[1]
    return sections


def identifiers(formula: str) -> set[str]:
    names = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", formula))
    return {n for n in names if n not in KEYWORDS}


def lint(loaded: LoadedContract) -> list[Finding]:
    c = loaded.contract
    out: list[Finding] = []
    cards = card_sections(loaded.cards_text)
    signals = set(c.signals)

    for rid, r in c.requirements.items():
        where = f"requirement {rid}"
        if not r.premises:
            out.append(Finding(where, "names no premises; every requirement relies on at least one"))
        for p in r.premises:
            if p not in c.premises:
                out.append(Finding(where, f"relies on undefined premise {p}"))
        for a in r.applies_to:
            if a != "all" and a not in c.actions:
                out.append(Finding(where, f"applies to unknown action {a}"))
        if r.kind == "guard" and not r.applies_to:
            out.append(Finding(where, "is a guard but applies to no action"))
        out += _check_formula(where, r.stl, loaded, signals, past_only=(r.kind == "guard"))

    for pid, p in c.premises.items():
        where = f"premise {pid}"
        card = cards.get(p.card)
        if card is None:
            out.append(Finding(where, f"has no card '## {p.card}' in PREMISE_CARDS.md"))
        else:
            for field in CARD_FIELDS:
                if not card.get(field):
                    out.append(Finding(where, f"card field '{field}' is missing or empty"))
        if p.on_alarm.response == "adapt":
            if p.on_alarm.adapt is None:
                out.append(Finding(where, "responds 'adapt' but says nothing about what it adapts"))
            elif p.on_alarm.adapt.constant not in c.constants:
                out.append(Finding(where, f"adapts unknown constant {p.on_alarm.adapt.constant}"))
        if p.diagnostic is None:
            if card is not None and "no diagnostic" not in card.get("Diagnostic", "").lower():
                out.append(Finding(where, "has no diagnostic, and its card doesn't say so"))
        else:
            out += _check_formula(where, p.diagnostic, loaded, signals, past_only=True)

    used = {p for r in c.requirements.values() for p in r.premises}
    for pid, p in c.premises.items():
        if pid not in used and not p.global_:
            out.append(Finding(f"premise {pid}", "no requirement relies on it, and it isn't global"))
    return out


def _check_formula(where, text, loaded, signals, past_only) -> list[Finding]:
    out = []
    try:
        formula = fill(text, loaded.contract.constants)
    except KeyError as e:
        return [Finding(where, str(e))]
    names = identifiers(formula)
    unknown = names - signals
    if unknown:
        out.append(Finding(where, f"uses undeclared signals {sorted(unknown)}"))
    if past_only:
        future = set(re.findall(r"[A-Za-z]+", formula)) & FUTURE_OPS
        if future:
            out.append(Finding(where, f"uses future operators {sorted(future)}; guards must be past-time"))
    if not unknown:
        err = parse_check(formula, sorted(names))
        if err:
            out.append(Finding(where, f"STL doesn't parse: {err}"))
    return out
