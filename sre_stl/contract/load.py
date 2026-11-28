"""Load a contract pack and fill in its constants."""

import hashlib
import string
from dataclasses import dataclass
from pathlib import Path

import yaml

from sre_stl.contract.schema import Contract


@dataclass(frozen=True)
class LoadedContract:
    contract: Contract
    path: Path
    hash: str
    cards_text: str

    def formula(self, text: str, constants: dict[str, float] | None = None) -> str:
        """Substitute {name} constants into an STL formula."""
        values = dict(self.contract.constants)
        if constants:
            values.update(constants)
        return fill(text, values)


def fill(text: str, values: dict[str, float]) -> str:
    names = [f for _, f, _, _ in string.Formatter().parse(text) if f]
    missing = [n for n in names if n not in values]
    if missing:
        raise KeyError(f"unknown constants {missing} in {text!r}")
    return text.format(**{k: _num(v) for k, v in values.items()})


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def load_contract(pack_dir: str | Path) -> LoadedContract:
    pack = Path(pack_dir)
    raw = (pack / "contract.yaml").read_bytes()
    cards_path = pack / "PREMISE_CARDS.md"
    cards = cards_path.read_text() if cards_path.exists() else ""
    contract = Contract.model_validate(yaml.safe_load(raw))
    digest = hashlib.sha256(raw + cards.encode()).hexdigest()[:16]
    return LoadedContract(contract=contract, path=pack, hash=digest, cards_text=cards)
