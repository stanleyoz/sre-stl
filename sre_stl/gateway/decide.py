"""The gateway's decision: guards + premise diagnostics -> autonomy level (DESIGN §10).

Pure function of the contract, the signal bindings the gateway built itself, and
the proposed action. No model is involved, and nothing the agent claims about
the system's state is an input (premise P7).
"""

from dataclasses import asdict, dataclass, field

from sre_stl.contract.load import LoadedContract
from sre_stl.gateway.safe_eval import safe_eval
from sre_stl.stl.engine import robustness

ORDER = ["REFUSE", "L1", "L2", "L3"]


@dataclass
class Verdict:
    id: str
    formula: str
    rho: float | None
    status: str  # guards: ok | violated | unavailable; premises: ok | adapted | alarm | unavailable
    detail: str = ""


@dataclass
class Decision:
    action: str
    params: dict
    level: str
    reasons: list[str]
    guards: list[Verdict] = field(default_factory=list)
    premises: list[Verdict] = field(default_factory=list)
    constants_in_effect: dict = field(default_factory=dict)
    min_margin: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _cap(level: str, cap: str) -> str:
    return ORDER[min(ORDER.index(level), ORDER.index(cap))]


def _last(series: dict[str, list[float]]) -> dict[str, float]:
    return {k: v[-1] for k, v in series.items() if v}


def _eval(loaded: LoadedContract, text: str, series, constants) -> tuple[str, float | None, str]:
    formula = loaded.formula(text, constants)
    try:
        return formula, robustness(formula, series), ""
    except KeyError as e:
        return formula, None, f"signal unavailable: {e}"


def applicable_requirements(loaded: LoadedContract, action: str, params: dict, kind: str = "guard") -> list[str]:
    """Guards checked for this action, or (kind="guarantee") guarantees the action is meant to achieve."""
    out = []
    for rid, r in loaded.contract.requirements.items():
        if r.kind != kind:
            continue
        if "all" not in r.applies_to and action not in r.applies_to:
            continue
        if r.when:
            try:
                if not safe_eval(r.when, params):
                    continue
            except KeyError:
                pass  # a condition on a param the action lacks: apply the guard (fail closed)
        out.append(rid)
    return out


def decide(loaded: LoadedContract, action: str, params: dict, series: dict[str, list[float]]) -> Decision:
    c = loaded.contract
    if action not in c.actions:
        return Decision(action, params, "REFUSE", [f"unknown action {action}: not in the contract"])

    reqs = applicable_requirements(loaded, action, params)
    # A guarantee's premises must hold at the moment of acting to achieve it
    # (enforcement obligation, METHOD_GUIDE), so they're checked now as well.
    aims = applicable_requirements(loaded, action, params, kind="guarantee")
    premise_ids = sorted(
        {p for rid in reqs + aims for p in c.requirements[rid].premises}
        | {pid for pid, p in c.premises.items() if p.global_}
    )
    constants = dict(c.constants)
    scalars = _last(series)
    level = c.actions[action].ceiling
    reasons: list[str] = []
    premises: list[Verdict] = []

    for pid in premise_ids:
        p = c.premises[pid]
        if p.diagnostic is None:
            premises.append(Verdict(pid, "", None, "no_diagnostic"))
            continue
        formula, rho, detail = _eval(loaded, p.diagnostic, series, constants)
        if rho is None:
            premises.append(Verdict(pid, formula, None, "unavailable", detail))
            if p.diagnostic_unavailable == "stop":
                level = _cap(level, "L1")
                reasons.append(f"{pid} diagnostic unavailable: stop, recommend only")
            else:
                level = _cap(level, "L2")
                reasons.append(f"{pid} diagnostic unavailable: a person decides")
            continue
        if rho >= 0:
            premises.append(Verdict(pid, formula, rho, "ok"))
            continue
        adapt = p.on_alarm.adapt if p.on_alarm.response == "adapt" else None
        names = {**constants, **scalars}
        if adapt and safe_eval(adapt.until, names):
            add = safe_eval(adapt.add, names)
            constants[adapt.constant] = constants[adapt.constant] + add
            premises.append(Verdict(pid, formula, rho, "adapted", f"{adapt.constant} += {add}"))
            reasons.append(f"{pid} out of bound: adapted {adapt.constant} to {constants[adapt.constant]}")
        else:
            premises.append(Verdict(pid, formula, rho, "alarm"))
            level = _cap(level, "L1")
            reasons.append(f"{pid} in alarm ({p.premise}): stop, recommend only")

    guards: list[Verdict] = []
    for rid in reqs:
        formula, rho, detail = _eval(loaded, c.requirements[rid].stl, series, constants)
        status = "unavailable" if rho is None else ("violated" if rho < 0 else "ok")
        guards.append(Verdict(rid, formula, rho, status, detail))

    bad = [g for g in guards if g.status != "ok"]
    margins = [g.rho for g in guards if g.rho is not None]
    min_margin = min(margins) if margins else None
    if bad:
        level = "REFUSE"
        reasons = [
            f"{g.id} {g.status}: {c.requirements[g.id].reads.format(**_fmt(constants))}"
            + (f" (rho={g.rho:.3f})" if g.rho is not None else f" ({g.detail})")
            for g in bad
        ] + reasons
    elif min_margin is not None and min_margin < c.autonomy.epsilon and level == "L3":
        level = "L2"
        reasons.append(f"smallest margin {min_margin:.3f} is under epsilon {c.autonomy.epsilon}: needs approval")
    if level == "L2" and c.actions[action].ceiling == "L2" and not any("ceiling" in r for r in reasons):
        reasons.append(f"{action} is tier {c.actions[action].tier}: its ceiling is approval (L2)")

    return Decision(action, params, level, reasons, guards, premises,
                    {k: v for k, v in constants.items() if v != c.constants.get(k)}, min_margin)


def _fmt(constants: dict) -> dict:
    return {k: (int(v) if float(v).is_integer() else v) for k, v in constants.items()}
