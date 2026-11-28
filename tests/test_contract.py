import shutil
from pathlib import Path

import pytest
import yaml

from sre_stl.contract.lint import lint
from sre_stl.contract.load import load_contract

ROOT = Path(__file__).resolve().parents[1]
TRADEPASS = ROOT / "packs" / "tradepass"
DUMMY = ROOT / "packs" / "_dummy"


def test_tradepass_contract_lints_clean():
    findings = lint(load_contract(TRADEPASS))
    assert findings == [], [str(f) for f in findings]


def test_dummy_contract_lints_clean():
    assert lint(load_contract(DUMMY)) == []


def test_hash_changes_with_the_cards(tmp_path):
    pack = _copy(tmp_path)
    before = load_contract(pack).hash
    (pack / "PREMISE_CARDS.md").write_text((pack / "PREMISE_CARDS.md").read_text() + "\n")
    assert load_contract(pack).hash != before


def _copy(tmp_path) -> Path:
    dst = tmp_path / "pack"
    shutil.copytree(DUMMY, dst)
    return dst


def _mutate(tmp_path, change) -> list[str]:
    pack = _copy(tmp_path)
    data = yaml.safe_load((pack / "contract.yaml").read_text())
    change(data, pack)
    (pack / "contract.yaml").write_text(yaml.safe_dump(data))
    return [str(f) for f in lint(load_contract(pack))]


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda d, p: d["requirements"]["R1"].update(premises=[]), "names no premises"),
        (lambda d, p: d["requirements"]["R1"].update(premises=["P9"]), "undefined premise P9"),
        (lambda d, p: d["requirements"]["R1"].update(applies_to=["fly"]), "unknown action fly"),
        (lambda d, p: d["requirements"]["R1"].update(stl="eventually[0:5](load <= 1)"), "future operators"),
        (lambda d, p: d["requirements"]["R1"].update(stl="speed <= 1"), "undeclared signals"),
        (lambda d, p: d["requirements"]["R1"].update(stl="load <= {nope}"), "unknown constants"),
        (lambda d, p: d["requirements"]["R1"].update(stl="historically[0:3](load <="), "doesn't parse"),
        (lambda d, p: d["premises"]["P1"].update(card="P7"), "has no card"),
        (lambda d, p: d["premises"]["P1"].update(on_alarm={"response": "adapt"}), "says nothing about what it adapts"),
        (lambda d, p: d["premises"]["P1"].update(diagnostic=None), "card doesn't say so"),
    ],
)
def test_each_lint_rule(tmp_path, change, expected):
    findings = _mutate(tmp_path, change)
    assert any(expected in f for f in findings), findings


def test_card_without_blind_spots_is_refused(tmp_path):
    pack = _copy(tmp_path)
    cards = (pack / "PREMISE_CARDS.md").read_text().replace("| Blind spots | Fresh but wrong data |", "| Blind spots |  |")
    (pack / "PREMISE_CARDS.md").write_text(cards)
    findings = [str(f) for f in lint(load_contract(pack))]
    assert any("'Blind spots' is missing or empty" in f for f in findings), findings


def test_unused_non_global_premise_is_refused(tmp_path):
    def change(d, p):
        d["premises"]["P2"] = dict(d["premises"]["P1"], card="P1")
    findings = _mutate(tmp_path, change)
    assert any("premise P2: no requirement relies on it" in f for f in findings), findings
