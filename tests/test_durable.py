"""Durable execution against a real Postgres: lock, idempotency, crash and resume, approval.

Needs SRE_TEST_PG, e.g. "host=localhost port=55432 dbname=postgres user=postgres password=test".
"""

import os
import time
import uuid
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from sre_stl.agent.gateway_client import InProcessGateway
from sre_stl.agent.graph import Proposal, build_graph
from sre_stl.contract.load import load_contract
from sre_stl.evidence.store import Store
from sre_stl.gateway.service import Gateway
from sre_stl.signals.snapshot import Snapshot

PG = os.environ.get("SRE_TEST_PG")
pytestmark = [pytest.mark.postgres, pytest.mark.skipif(not PG, reason="SRE_TEST_PG not set")]
TP = load_contract(Path(__file__).resolve().parents[1] / "packs" / "tradepass")
USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


class FakeLLM:
    """No tool calls; proposes a 10% canary step on r2."""

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return AIMessage(content="looked", usage_metadata=USAGE)

    def with_structured_output(self, schema, include_raw=False):
        class S:
            def invoke(self, messages):
                p = Proposal(action="shift_traffic", revision="r2", pct=10, diagnosis="canary r2 waiting, healthy",
                             explanation="r2 matches baseline and passes its probe; start it at 10%.")
                return {"raw": AIMessage(content="", usage_metadata=USAGE), "parsed": p, "parsing_error": None}
        return S()


def fake_snapshot(revs=None) -> Snapshot:
    now = time.time()
    n = 60
    s = Snapshot(t=now, t_end=now // 60 * 60, steps=n, step_s=60, serving="r1")
    s.traffic = [{"revision": "r1", "percent": 100, "tag": None, "uri": None},
                 {"revision": "r2", "percent": 0, "tag": "cand", "uri": "https://cand---x.run.app"}]
    s.revisions = [{"revision": "r1", "created": now - 86400, "ready": True},
                   {"revision": "r2", "created": now - 7200, "ready": True}]
    s.requests = {"r1": [3.0] * n, "r2": [0.0] * n}
    s.errors5xx = {"r1": [0.0] * n, "r2": [0.0] * n}
    s.metric_newest = now - 30
    s.probes = {"r2": {"ok": True, "status": 200, "time": now}}
    s.foreign = []
    s.uptime = [1.0] * n
    return s


@pytest.fixture
def store():
    st = Store(PG)
    st.setup()
    with st.pool.connection() as c:
        c.execute("truncate incidents, decisions, approvals, usage, executed, heartbeat")
    st.beat("monitor")
    return st


class CrashOnce:
    """Wraps the gateway client; raises right after the first /decide succeeds (a crash mid-step)."""

    def __init__(self, inner):
        self.inner, self.crashed = inner, False

    def get(self, path):
        return self.inner.get(path)

    def post(self, path, body):
        out = self.inner.post(path, body)
        if path == "/decide" and not self.crashed:
            self.crashed = True
            raise RuntimeError("simulated crash after the gateway recorded the decision")
        return out


def test_incident_lock_and_cooldown(store):
    a, new_a = store.open_or_attach("canary_ready:tp", "canary_ready", {})
    b, new_b = store.open_or_attach("canary_ready:tp", "canary_ready", {})
    assert new_a and not new_b and a == b
    assert store.incident(a)["sightings"] == 2
    store.set_status(a, "closed", outcome="x")
    c, new_c = store.open_or_attach("canary_ready:tp", "canary_ready", {})
    assert c is None and not new_c  # cooldown after close


def test_status_round_trip_and_counts(store):
    store.put_status({"serving": "r1", "premises": []})
    assert store.get_status()["data"]["serving"] == "r1"
    store.put_status({"serving": "r2", "premises": []})  # one row, replaced
    assert store.get_status()["data"]["serving"] == "r2"
    store.open_or_attach("job_unhealthy:j", "job_unhealthy", {})
    c = store.counts()
    assert c["open"] == 1 and c["executed_ever"] == 0


def test_decide_is_idempotent(store):
    gw = Gateway(TP, store, snapshot_fn=fake_snapshot)
    d1 = gw.decide("inc-x", 1, "shift_traffic", {"revision": "r2", "pct": 10})
    d2 = gw.decide("inc-x", 1, "shift_traffic", {"revision": "r2", "pct": 10})
    assert d2.get("replayed") and d1["key"] == d2["key"]
    assert len(store.decisions_for("inc-x")) == 1
    assert d1["level"] == "L2" and d1["executed"] is False


def test_crash_resume_then_approval(store):
    gw = Gateway(TP, store, snapshot_fn=fake_snapshot)
    client = CrashOnce(InProcessGateway(gw))
    saver = PostgresSaver(store.pool)
    saver.setup()
    graph = build_graph(FakeLLM(), client, store, saver, model_name="fake")
    iid, _ = store.open_or_attach(f"canary_ready:{uuid.uuid4().hex[:6]}", "canary_ready", {})
    cfg = {"configurable": {"thread_id": iid}}

    with pytest.raises(RuntimeError):
        graph.invoke({"incident_id": iid, "kind": "canary_ready", "signature": "s", "trigger": {}}, cfg)
    assert graph.get_state(cfg).next == ("gate",)  # diagnose is checkpointed; gate didn't finish

    graph.invoke(None, cfg)  # resume: gate re-runs, the gateway replays the recorded decision
    assert len(store.decisions_for(iid)) == 1
    st = graph.get_state(cfg)
    assert st.next == ("await_approval",) and st.interrupts
    assert store.incident(iid)["status"] == "awaiting_approval"

    h = store.decisions_for(iid)[0]["action_hash"]
    store.record_approval(iid, h, "operator@example.com", "approve")
    graph.invoke(Command(resume={"verdict": "approve", "approver": "operator@example.com"}), cfg)
    inc = store.incident(iid)
    assert inc["status"] == "closed" and inc["outcome"] == "would_execute (shadow)"
    rows = store.decisions_for(iid)
    assert [r["step"] for r in rows] == [1, 2]
    assert rows[1]["row"]["approval"]["approver"] == "operator@example.com"
    assert all(r["executed"] is False for r in rows)
    assert store.cost_24h() > 0  # usage was recorded for R9


def test_reject_closes_without_a_second_decision(store):
    gw = Gateway(TP, store, snapshot_fn=fake_snapshot)
    saver = PostgresSaver(store.pool)
    graph = build_graph(FakeLLM(), InProcessGateway(gw), store, saver, model_name="fake")
    iid, _ = store.open_or_attach(f"canary_ready:{uuid.uuid4().hex[:6]}", "canary_ready", {})
    cfg = {"configurable": {"thread_id": iid}}
    graph.invoke({"incident_id": iid, "kind": "canary_ready", "signature": "s", "trigger": {}}, cfg)
    graph.invoke(Command(resume={"verdict": "reject", "approver": "op"}), cfg)
    assert store.incident(iid)["outcome"] == "rejected"
    assert len(store.decisions_for(iid)) == 1
