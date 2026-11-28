"""STL evaluation with RTAMT, discrete time on a 1-minute grid.

Time is in grid steps (one step = the contract's grid.step_s), so a bound like
once[0:30] means the last 30 steps. Signals are piecewise-constant between
samples. Robustness is returned at the last step: the decision instant.
Formulas normalise their own atoms (for example (err_c - err_b) / delta <= 1),
so margins are dimensionless and comparable across requirements.
"""

import re

import rtamt

_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_KEYWORDS = {
    "once", "historically", "since", "prev", "and", "or", "not", "implies", "abs",
    "eventually", "always", "until", "unless", "next",
}


def variables(formula: str) -> list[str]:
    return sorted({n for n in _IDENT.findall(formula) if n not in _KEYWORDS})


def _spec(formula: str, names: list[str]) -> rtamt.StlDiscreteTimeSpecification:
    spec = rtamt.StlDiscreteTimeSpecification()
    for n in names:
        spec.declare_var(n, "float")
    spec.spec = formula
    spec.parse()
    return spec


def parse_check(formula: str, names: list[str]) -> str | None:
    """Return None if the formula parses, else the parser's message."""
    try:
        _spec(formula, names)
    except Exception as e:  # rtamt raises several exception types
        return str(e) or type(e).__name__
    return None


def robustness(formula: str, series: dict[str, list[float]]) -> float:
    """Robustness of `formula` at the last step of `series` (all equal length)."""
    names = variables(formula)
    missing = [n for n in names if n not in series]
    if missing:
        raise KeyError(f"no signal for {missing}")
    length = len(series[names[0]]) if names else 1
    for n in names:
        if len(series[n]) != length:
            raise ValueError(f"signal {n} has {len(series[n])} samples, expected {length}")
    spec = _spec(formula, names)
    data = {"time": list(range(length))}
    data.update({n: [float(x) for x in series[n]] for n in names})
    result = spec.evaluate(data)
    return float(result[-1][1])
