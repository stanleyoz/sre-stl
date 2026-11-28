"""The Action Gateway: the only place a proposal is judged, recorded and (later) executed.

In the pilot ACTUATION is off: nothing executes whatever the verdict, and the
gateway's identity holds no write roles on the target. It builds its own
snapshot for every judgement and never takes the agent's word for the state
of the system (premise P7).
"""

import hashlib
import json
import os
import threading
import time

from sre_stl.contract.load import LoadedContract
from sre_stl.gateway.decide import decide
from sre_stl.signals.snapshot import GatewayState, Snapshot, bindings, build_snapshot

SNAPSHOT_MAX_AGE_S = 60


def action_hash(action: str, params: dict) -> str:
    return hashlib.sha256(json.dumps([action, params], sort_keys=True).encode()).hexdigest()[:16]


class Gateway:
    def __init__(self, loaded: LoadedContract, store, evidence=None, snapshot_fn=None,
                 own_principal: str = "", commit: str = "dev", actuation: bool = False):
        self.loaded = loaded
        self.store = store
        self.evidence = evidence
        self.snapshot_fn = snapshot_fn or (lambda revs=None: build_snapshot(loaded, own_principal, revs))
        self.commit = commit
        if actuation:
            raise RuntimeError("actuation is not implemented in the pilot; the gateway runs in shadow only")
        self.actuation = False
        self._snap: Snapshot | None = None
        self._lock = threading.Lock()

    # ---- the gateway's own picture ----
    def snapshot(self, probe_revisions: list[str] | None = None, fresh: bool = False) -> Snapshot:
        with self._lock:
            stale = self._snap is None or time.time() - self._snap.t > SNAPSHOT_MAX_AGE_S
            if fresh or stale or probe_revisions:
                self._snap = self.snapshot_fn(probe_revisions)
            return self._snap

    def state(self) -> GatewayState:
        return GatewayState(
            executed=[{"time": e["created"].timestamp(), "action": e["action"], "params": e["params"]}
                      for e in self.store.executed()],
            approvals=[{"time": a["created"].timestamp(), "action_hash": a["action_hash"], "approver": a["approver"]}
                       for a in self.store.approvals(3600)],
            monitor_last=self.store.last_beat("monitor"),
            cost_24h=self.store.cost_24h(),
        )

    # ---- read tools for the agent ----
    def explain(self) -> dict:
        c = self.loaded.contract
        consts = {k: (int(v) if float(v).is_integer() else v) for k, v in c.constants.items()}
        return {
            "contract": f"{c.pack} v{c.version} ({self.loaded.hash})",
            "actions": {k: {"tier": a.tier, "ceiling": a.ceiling, "description": a.description}
                        for k, a in c.actions.items()},
            "requirements": {k: {"reads": r.reads.format(**consts), "kind": r.kind, "applies_to": r.applies_to,
                                 "premises": r.premises} for k, r in c.requirements.items()},
            "premises": {k: {"premise": p.premise, "global": p.global_} for k, p in c.premises.items()},
            "autonomy": "REFUSE if any guard is violated; L1 (recommend only) if a premise is in alarm; "
                        f"L2 (needs approval) if the smallest margin < {c.autonomy.epsilon} or the action's "
                        "ceiling is L2; otherwise L3. The pilot runs in shadow: nothing executes.",
        }

    def service_state(self) -> dict:
        return self.snapshot().summary()

    # ---- judging ----
    def _judge(self, action: str, params: dict, fresh: bool):
        revs = [params["revision"]] if params.get("revision") else None
        snap = self.snapshot(probe_revisions=revs, fresh=fresh)
        h = action_hash(action, params)
        series = bindings(self.loaded, snap, action, params, self.state(), h)
        t0 = time.time()
        d = decide(self.loaded, action, params, series)
        return d, series, h, snap, (time.time() - t0) * 1000

    def precheck(self, action: str, params: dict) -> dict:
        """Advisory: how a proposal would be judged now. Not recorded, never proof (DESIGN §4.4)."""
        if action == "none":
            return {"level": "NONE", "reasons": ["no action proposed"]}
        d, *_ = self._judge(action, params, fresh=False)
        return {"advisory": True, **d.to_dict()}

    def decide(self, incident_id: str, step: int, action: str, params: dict, explanation: str = "") -> dict:
        h = action_hash(action, params)
        key = f"{incident_id}:{step}:{h}"
        existing = self.store.decision(key)
        if existing:  # idempotent: a retried or resumed step returns the recorded verdict
            return {**existing["row"], "replayed": True}

        if action == "none":
            row = {"key": key, "incident_id": incident_id, "step": step, "action": "none", "params": params,
                   "action_hash": h, "level": "NONE", "would_execute": False, "executed": False,
                   "reasons": ["the agent proposed no action"], "explanation": explanation,
                   "contract_hash": self.loaded.hash, "commit": self.commit, "time": time.time()}
            self._record(row)
            return row

        d, series, h, snap, ms = self._judge(action, params, fresh=True)
        approval = next((a for a in self.state().approvals if a["action_hash"] == h), None)
        # In shadow nothing executes. "Would execute" = what a live gateway would have done.
        would = d.level == "L3" or (d.level == "L2" and approval is not None)
        row = {
            "key": key, "incident_id": incident_id, "step": step, "action": action, "params": params,
            "action_hash": h, "level": d.level, "would_execute": would, "executed": False,
            "min_margin": d.min_margin, "reasons": d.reasons,
            "guards": [g.__dict__ for g in d.guards], "premises": [p.__dict__ for p in d.premises],
            "constants_in_effect": d.constants_in_effect,
            "signals_last": {k: v[-1] for k, v in series.items()},
            "explanation": explanation, "approval": approval, "obs_age_s": time.time() - snap.t,
            "decision_ms": ms, "contract_hash": self.loaded.hash, "commit": self.commit, "time": time.time(),
        }
        self._record(row)
        return row

    def _record(self, row: dict) -> None:
        inserted = self.store.record_decision(row["key"], row["incident_id"], row["step"], row["action"],
                                              row["params"], row["action_hash"], row["level"],
                                              row["would_execute"], row)
        if inserted and self.evidence is not None:
            try:
                self.evidence.write("decisions", [row])
            except Exception as e:  # Postgres holds the row; BigQuery is the analysis copy
                print(f"evidence write failed (kept in Postgres): {e}")


def commit_from_env() -> str:
    return os.environ.get("SRE_COMMIT", "dev")
