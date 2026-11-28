"""sre-monitor: the 5-minute job. Snapshot -> evidence -> premise states -> incidents -> sweep.

Runs as sre-monitor@, which can only read the target project.
"""

import os
import sys
import time
from pathlib import Path

from sre_stl.agent.gateway_client import GatewayClient
from sre_stl.contract.load import load_contract
from sre_stl.evidence.bq import Evidence
from sre_stl.evidence.store import Store
from sre_stl.gateway.decide import Verdict, _eval
from sre_stl.gateway.service import Gateway
from sre_stl.signals.snapshot import Snapshot, bindings

JOB_MAX_AGE_H = 26
BAD_SERVING_RATE = 0.02
BAD_SERVING_MIN_REQUESTS = 20


def premise_states(gw: Gateway, snap: Snapshot) -> list[tuple[str, str | None, Verdict]]:
    """Each premise's diagnostic now: standing ones once, per-revision ones for each candidate."""
    loaded, out = gw.loaded, []
    state = gw.state()
    subjects: list[str | None] = [None] + [c["revision"] for c in snap.candidates()]
    for subject in subjects:
        params = {"revision": subject} if subject else {}
        series = bindings(loaded, snap, "shift_traffic", params, state, "")
        for pid, p in loaded.contract.premises.items():
            if p.diagnostic is None:
                continue
            formula, rho, detail = _eval(loaded, p.diagnostic, series, loaded.contract.constants)
            per_rev = any(v in formula for v in ("probe_ok", "n_c_hold", "err_c"))
            if per_rev != (subject is not None):
                continue
            status = "unavailable" if rho is None else ("ok" if rho >= 0 else "alarm")
            out.append((pid, subject, Verdict(pid, formula, rho, status, detail)))
    return out


def detect(snap: Snapshot, states) -> list[dict]:
    found = []
    cands = snap.candidates()
    if cands:
        found.append({"signature": "canary_ready:tradepass", "kind": "canary_ready",
                      "trigger": {"candidates": [c["revision"] for c in cands], "serving": snap.serving}})
    if snap.serving and snap.serving in snap.requests:
        n = sum(snap.requests[snap.serving][-15:])
        e = sum(snap.errors5xx.get(snap.serving, [0.0] * snap.steps)[-15:])
        if n >= BAD_SERVING_MIN_REQUESTS and e / n >= BAD_SERVING_RATE:
            found.append({"signature": "bad_serving:tradepass", "kind": "bad_serving",
                          "trigger": {"serving": snap.serving, "requests_15m": n, "errors5xx_15m": e}})
    for job, js in snap.jobs.items():
        latest, last_ok = js.get("latest"), js.get("last_success")
        failed = latest and latest["status"] == "failed"
        stale = last_ok is None or (snap.t - last_ok) > JOB_MAX_AGE_H * 3600
        if failed or stale:
            found.append({"signature": f"job_unhealthy:{job}", "kind": "job_unhealthy",
                          "trigger": {"job": job, "latest": latest, "last_success": last_ok,
                                      "reason": "failed" if failed else f"no success in {JOB_MAX_AGE_H} h"}})
    for pid, subject, v in states:
        if subject is None and v.status in ("alarm", "unavailable"):
            found.append({"signature": f"premise_alarm:{pid}", "kind": "premise_alarm",
                          "trigger": {"premise": pid, "status": v.status, "rho": v.rho, "formula": v.formula,
                                      "detail": v.detail, "errors": snap.errors}})
    return found


def run() -> int:
    t0 = time.time()
    loaded = load_contract(Path(os.environ.get("SRE_PACK", "packs/tradepass")))
    store = Store()
    store.setup()
    evidence = Evidence()
    gw = Gateway(loaded, store, evidence, own_principal=os.environ.get("SRE_GATEWAY_PRINCIPAL", ""))
    snap = gw.snapshot(fresh=True)
    key = f"snap:{int(snap.t)}"
    evidence.write("snapshots", [{"time": snap.t, "key": key, "contract_hash": loaded.hash, "summary": snap.summary()}])
    store.beat("monitor")  # before premise states, so P9 judges this run as alive
    states = premise_states(gw, snap)
    evidence.write("premise_states", [
        {"time": snap.t, "key": f"{key}:{pid}:{subj or '-'}", "premise": pid, "subject": subj, "status": v.status,
         "rho": v.rho, "formula": v.formula, "contract_hash": loaded.hash} for pid, subj, v in states])

    incidents = detect(snap, states)
    summary = snap.summary()
    store.put_status({
        "time": snap.t, "duration_s": round(time.time() - t0, 1),
        "contract": {"pack": loaded.contract.pack, "version": loaded.contract.version, "hash": loaded.hash},
        "commit": os.environ.get("SRE_COMMIT", "dev"),
        "serving": summary["serving"], "candidates": summary["candidates"],
        "requests_60m": summary["requests_60m"], "errors5xx_60m": summary["errors5xx_60m"],
        "metric_age_s": summary["metric_age_s"], "metric_gap_steps": summary["metric_gap_steps"],
        "uptime_fraction_60m": summary["uptime_fraction_60m"],
        "foreign_writes_60m": summary["foreign_writes_60m"],
        "probes": {r: {"ok": p["ok"], "status": p.get("status"), "ms": p.get("ms")} for r, p in snap.probes.items()},
        "jobs": {j: {"status": (v.get("latest") or {}).get("status"),
                     "last_success_h": None if not v.get("last_success") else round((snap.t - v["last_success"]) / 3600, 1)}
                 for j, v in snap.jobs.items()},
        "premises": [{"id": pid, "subject": subj, "status": v.status, "rho": v.rho} for pid, subj, v in states],
        "triggers": [i["signature"] for i in incidents],
        "errors": snap.errors,
    })
    agent_url = os.environ.get("SRE_AGENT_URL")
    if agent_url:
        agent = GatewayClient(agent_url)
        for inc in incidents:
            try:
                print("incident", inc["signature"], agent.post("/incident", inc))
            except Exception as e:
                print("incident post failed", inc["signature"], e)
        try:
            print("sweep", agent.post("/sweep", {}))
        except Exception as e:
            print("sweep failed", e)
    print(f"monitor ok: {len(states)} premise states, {len(incidents)} incident triggers, "
          f"errors={snap.errors}, {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(run())
