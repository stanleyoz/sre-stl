"""A Snapshot: the gateway's own picture of the target, on the contract's grid.

Each source is read independently; a source that fails is recorded in
`errors` and its signals are simply absent, so the premise or guard that needs
them is judged "unavailable" and its declared response applies (fail closed).
"""

import math
import time
from dataclasses import dataclass, field

from sre_stl.contract.load import LoadedContract
from sre_stl.signals import sources

PROBE_FRESH_S = 600


@dataclass
class GatewayState:
    """What the gateway knows from its own records (Postgres), not from the target."""

    executed: list[dict] = field(default_factory=list)   # {time, action, params}
    approvals: list[dict] = field(default_factory=list)  # {time, action_hash, approver}
    monitor_last: float | None = None
    cost_24h: float | None = 0.0


@dataclass
class Snapshot:
    t: float
    t_end: float
    steps: int
    step_s: int
    serving: str | None = None
    traffic: list[dict] = field(default_factory=list)
    revisions: list[dict] = field(default_factory=list)
    requests: dict[str, list[float]] = field(default_factory=dict)  # revision -> per-step total
    errors5xx: dict[str, list[float]] = field(default_factory=dict)  # revision -> per-step 5xx
    metric_newest: float | None = None
    probes: dict[str, dict] = field(default_factory=dict)             # revision -> probe result
    foreign: list[dict] | None = None
    uptime: list[float] | None = None
    jobs: dict = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    # ----- derived -----
    def step_of(self, ts: float) -> int | None:
        k = self.steps - 1 - int(math.floor((self.t_end - ts) / self.step_s))
        return min(k, self.steps - 1) if k >= 0 else None

    def err_rate(self, rev: str) -> list[float] | None:
        known = {r["revision"] for r in self.revisions}
        if known and rev not in known:
            return None
        n = self.requests.get(rev, [0.0] * self.steps)
        e = self.errors5xx.get(rev, [0.0] * self.steps)
        return [ei / ni if ni else 0.0 for ei, ni in zip(e, n)]

    def metric_gap(self) -> float | None:
        if self.serving is None or "monitoring" in self.errors:
            return None
        longest = run = 0
        for x in self.requests.get(self.serving, [0.0] * self.steps):
            run = run + 1 if x == 0 else 0
            longest = max(longest, run)
        return float(longest)

    def candidates(self) -> list[dict]:
        """Tagged revisions newer than the serving one, with no traffic: canaries waiting."""
        created = {r["revision"]: r for r in self.revisions}
        serving_created = created.get(self.serving, {}).get("created", 0)
        out = []
        for t in self.traffic:
            r = created.get(t["revision"])
            if t["tag"] and t["percent"] == 0 and r and r["ready"] and r["created"] > serving_created:
                out.append({**t, "created": r["created"]})
        seen, uniq = set(), []
        for c in sorted(out, key=lambda c: -c["created"]):
            if c["revision"] not in seen:
                seen.add(c["revision"])
                uniq.append(c)
        return uniq

    def tag_uri(self, rev: str) -> str | None:
        return next((t["uri"] for t in self.traffic if t["revision"] == rev and t["uri"] and t["tag"]), None)

    def summary(self) -> dict:
        return {
            "t": self.t, "serving": self.serving,
            "traffic": [t for t in self.traffic if t["percent"]],
            "candidates": [c["revision"] for c in self.candidates()],
            "requests_60m": {r: sum(v) for r, v in self.requests.items()},
            "errors5xx_60m": {r: sum(v) for r, v in self.errors5xx.items()},
            "metric_age_s": None if self.metric_newest is None else round(self.t - self.metric_newest),
            "metric_gap_steps": self.metric_gap(),
            "probes": self.probes,
            "foreign_writes_60m": self.foreign,
            "uptime_fraction_60m": None if self.uptime is None else round(sum(self.uptime) / len(self.uptime), 3),
            "jobs": self.jobs,
            "errors": self.errors,
        }


def build_snapshot(loaded: LoadedContract, own_principal: str = "", probe_revisions: list[str] | None = None) -> Snapshot:
    c = loaded.contract
    tg, step, n = c.target, c.grid.step_s, c.grid.horizon_steps
    now = time.time()
    t_end = math.floor(now / step) * step
    start = t_end - n * step
    s = Snapshot(t=now, t_end=t_end, steps=n, step_s=step)

    try:
        st = sources.service_state(tg.project, tg.region, tg.service)
        s.traffic, s.revisions = st["traffic"], st["revisions"]
        live = [t for t in s.traffic if t["percent"]]
        s.serving = max(live, key=lambda t: t["percent"])["revision"] if live else None
    except Exception as e:
        s.errors["run_admin"] = f"{type(e).__name__}: {e}"

    try:
        counts = sources.request_counts(tg.project, tg.service, start, t_end + step, step)
        for (rev, cls), pts in counts.items():
            tot = s.requests.setdefault(rev, [0.0] * n)
            err = s.errors5xx.setdefault(rev, [0.0] * n)
            for ts, v in pts:
                k = s.step_of(ts)
                if k is None:
                    continue
                tot[k] += v
                if cls == "5xx":
                    err[k] += v
        s.metric_newest = sources.newest_point_time(tg.project, tg.service)
    except Exception as e:
        s.errors["monitoring"] = f"{type(e).__name__}: {e}"

    revs = probe_revisions if probe_revisions is not None else [c_["revision"] for c_ in s.candidates()[:4]]
    for rev in revs:
        uri = s.tag_uri(rev)
        if uri:
            s.probes[rev] = sources.probe(uri, tg.probe_path, tg.probe_expect)

    try:
        s.foreign = sources.foreign_writes(tg.project, tg.service, start, own_principal)
    except Exception as e:
        s.errors["audit_log"] = f"{type(e).__name__}: {e}"

    if tg.uptime_check:
        try:
            cid = sources.uptime_check_id(tg.project, tg.uptime_check)
            pts = sources.uptime_passed(tg.project, cid, start, t_end + step, step) if cid else []
            if pts:
                series, last = [], pts[0][1]
                by_step = {s.step_of(ts): v for ts, v in pts}
                for k in range(n):  # uptime runs every few minutes: hold the last result
                    last = by_step.get(k, last)
                    series.append(1.0 if last >= 0.5 else 0.0)
                s.uptime = series
        except Exception as e:
            s.errors["uptime"] = f"{type(e).__name__}: {e}"

    try:
        s.jobs = sources.job_states(tg.project, tg.region, tg.jobs)
    except Exception as e:
        s.errors["jobs"] = f"{type(e).__name__}: {e}"
    return s


def bindings(loaded: LoadedContract, snap: Snapshot, action: str, params: dict,
             state: GatewayState, action_hash: str, now: float | None = None) -> dict[str, list[float]]:
    """The named signals the contract's formulas use, for this proposal. Absent = unavailable."""
    now = time.time() if now is None else now
    n = snap.steps
    const = lambda v: [float(v)] * n  # noqa: E731
    out: dict[str, list[float]] = {}

    def impulses(times) -> list[float]:
        series = [0.0] * n
        for t in times:
            k = snap.step_of(t)
            if k is not None:
                series[k] = 1.0
        return series

    recent = [e for e in state.executed if now - e["time"] <= 3600]
    out["act_count_60"] = const(len(recent))
    out["act_rollback"] = impulses(e["time"] for e in state.executed if e["action"] == "rollback")
    out["approved_this"] = impulses(a["time"] for a in state.approvals if a["action_hash"] == action_hash)
    target = params.get("revision")
    out["reverse_shift"] = impulses(
        e["time"] for e in state.executed
        if e["action"] in ("shift_traffic", "rollback") and target and e["params"].get("from_revision") == target
    )
    out["obs_age"] = const(max(0.0, now - snap.t))
    if state.cost_24h is not None:
        out["cost_24h"] = const(state.cost_24h)
    if state.monitor_last is not None:
        out["monitor_age"] = const(max(0.0, now - state.monitor_last))

    if "monitoring" not in snap.errors and snap.serving:
        base = snap.err_rate(snap.serving)
        if base is not None:
            out["err_b"] = base
            out["err_s"] = base
        if snap.metric_newest is not None:
            out["metric_age"] = const(max(0.0, snap.t - snap.metric_newest))
        gap = snap.metric_gap()
        if gap is not None:
            out["metric_gap"] = const(gap)
        if target:
            cand = snap.err_rate(target)
            if cand is not None:
                out["err_c"] = cand
                hold = int(loaded.contract.constants.get("hold", 20))
                out["n_c_hold"] = const(sum(snap.requests.get(target, [0.0] * n)[-hold:]))

    if target and target in snap.probes:
        pr = snap.probes[target]
        fresh = 1.0 if pr["ok"] and now - pr["time"] <= PROBE_FRESH_S else 0.0
        out["probe_ok_c"] = const(fresh)
        out["probe_ok_target"] = const(fresh)

    if snap.foreign is not None:
        out["foreign_writes"] = impulses(f["time"] for f in snap.foreign)
    if snap.uptime is not None:
        out["uptime_ok"] = snap.uptime
    return out
