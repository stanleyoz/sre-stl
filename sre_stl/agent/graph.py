"""The incident graph (DESIGN §7): diagnose -> gate -> [await approval] -> close.

One LangGraph thread per incident (thread_id = incident id), checkpointed in
Postgres, so an incident survives a restart and carries on from the last
completed node. The gateway's /decide is idempotent per (incident, step,
action), so a step re-run after a crash records nothing twice.
"""

import json
import os
from pathlib import Path
from typing import Any, Literal, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, Field

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text()
MAX_TOOL_ROUNDS = 6
PRICE_IN = float(os.environ.get("SRE_PRICE_IN_PER_M", "0.50"))    # USD per 1M input tokens (estimate)
PRICE_OUT = float(os.environ.get("SRE_PRICE_OUT_PER_M", "3.00"))  # USD per 1M output tokens (estimate)


class Proposal(BaseModel):
    action: Literal["none", "shift_traffic", "rollback", "rerun_job", "pause_schedule", "resume_schedule"]
    revision: str | None = Field(None, description="target revision for shift_traffic or rollback")
    pct: int | None = Field(None, description="percent of traffic for shift_traffic: 10, 50 or 100")
    job: str | None = Field(None, description="job name for job actions")
    diagnosis: str = Field(description="what you think is happening and how sure you are")
    explanation: str = Field(description="two to four sentences an on-call engineer could act on")

    def params(self) -> dict:
        return {k: v for k, v in {"revision": self.revision, "pct": self.pct, "job": self.job}.items() if v is not None}


class IncidentState(TypedDict, total=False):
    incident_id: str
    kind: str
    signature: str
    trigger: dict
    proposal: dict
    decision: dict
    approval: dict
    decision_after_approval: dict
    outcome: str
    summary: str


def make_tools(gw):
    @tool
    def get_service_state() -> str:
        """The gateway's current picture of TradePass: serving revision, traffic, waiting canaries,
        requests and 5xx per revision (last 60 min), metric age and gaps, probes, foreign writes,
        uptime fraction and job states."""
        return json.dumps(gw.get("/tools/service_state"), default=str)

    @tool
    def explain_contract() -> str:
        """The contract: actions with tiers and ceilings, requirements, premises and the autonomy rule."""
        return json.dumps(gw.get("/tools/explain"))

    @tool
    def precheck(action: str, revision: str | None = None, pct: int | None = None, job: str | None = None) -> str:
        """Advisory: how the gateway would judge this proposal now (level, guard and premise verdicts, reasons)."""
        params = {k: v for k, v in {"revision": revision, "pct": pct, "job": job}.items() if v is not None}
        r = gw.post("/precheck", {"action": action, "params": params})
        keep = {k: r.get(k) for k in ("level", "reasons", "min_margin")}
        keep["guards"] = [{k: g[k] for k in ("id", "status", "rho")} for g in r.get("guards", [])]
        keep["premises"] = [{k: p[k] for k in ("id", "status", "rho")} for p in r.get("premises", [])]
        return json.dumps(keep)

    return [get_service_state, explain_contract, precheck]


def build_graph(llm, gw, store, checkpointer, c_max: float = 1.0, model_name: str = ""):
    tools = make_tools(gw)
    by_name = {t.name: t for t in tools}

    def usage(incident_id, msg):
        u = getattr(msg, "usage_metadata", None) or {}
        tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
        store.record_usage(incident_id, model_name, tin, tout, tin * PRICE_IN / 1e6 + tout * PRICE_OUT / 1e6)

    def diagnose(state: IncidentState) -> dict:
        iid = state["incident_id"]
        if store.cost_24h() >= c_max:  # R9, enforced before spending rather than after
            p = Proposal(action="none", diagnosis="not diagnosed", explanation=f"agent spend cap of {c_max} USD/24h reached")
            return {"proposal": p.model_dump()}
        messages: list[Any] = [
            SystemMessage(INSTRUCTIONS),
            HumanMessage(f"Incident {iid}, kind {state['kind']}, signature {state['signature']}.\n"
                         f"Trigger: {json.dumps(state.get('trigger', {}), default=str)}"),
        ]
        bound = llm.bind_tools(tools)
        for _ in range(MAX_TOOL_ROUNDS):
            msg = bound.invoke(messages)
            usage(iid, msg)
            messages.append(msg)
            if not msg.tool_calls:
                break
            for call in msg.tool_calls:
                try:
                    out = by_name[call["name"]].invoke(call["args"])
                except Exception as e:  # a failed tool call is shown to the model, not hidden
                    out = f"tool error: {type(e).__name__}: {e}"
                messages.append(ToolMessage(content=str(out), tool_call_id=call["id"]))
        messages.append(HumanMessage("Now give your single proposal."))
        structured = llm.with_structured_output(Proposal, include_raw=True)
        res = structured.invoke(messages)
        usage(iid, res["raw"])
        p = res["parsed"] or Proposal(action="none", diagnosis="unparseable proposal",
                                      explanation="the model's proposal could not be parsed; no action")
        return {"proposal": p.model_dump()}

    def gate(state: IncidentState) -> dict:
        p = state["proposal"]
        params = {k: p[k] for k in ("revision", "pct", "job") if p.get(k) is not None}
        d = gw.post("/decide", {"incident_id": state["incident_id"], "step": 1, "action": p["action"],
                                "params": params, "explanation": p["explanation"]})
        store.touch(state["incident_id"])
        return {"decision": d}

    def route(state: IncidentState) -> str:
        return "await_approval" if state["decision"]["level"] == "L2" else "close"

    def await_approval(state: IncidentState) -> dict:
        store.set_status(state["incident_id"], "awaiting_approval")
        answer = interrupt({"incident_id": state["incident_id"], "decision_key": state["decision"]["key"],
                            "action_hash": state["decision"]["action_hash"]})
        store.set_status(state["incident_id"], "open")
        out: dict = {"approval": answer}
        if answer.get("verdict") == "approve":
            p = state["proposal"]
            params = {k: p[k] for k in ("revision", "pct", "job") if p.get(k) is not None}
            out["decision_after_approval"] = gw.post("/decide", {
                "incident_id": state["incident_id"], "step": 2, "action": p["action"], "params": params,
                "explanation": f"approved by {answer.get('approver')}"})
        return out

    def close(state: IncidentState) -> dict:
        d = state.get("decision_after_approval") or state["decision"]
        a = state.get("approval")
        if a and a.get("verdict") == "reject":
            outcome = "rejected"
        elif d["level"] == "NONE":
            outcome = "no_action"
        elif d["level"] == "REFUSE":
            outcome = "refused"
        elif d["level"] == "L1":
            outcome = "recommend_only"
        elif d.get("would_execute"):
            outcome = "would_execute (shadow)"
        else:
            outcome = d["level"]
        p = state["proposal"]
        summary = f"{p['action']} {json.dumps({k: p[k] for k in ('revision', 'pct', 'job') if p.get(k)})}: {p['explanation']}"
        store.set_status(state["incident_id"], "closed", outcome=outcome, summary=summary)
        return {"outcome": outcome, "summary": summary}

    g = StateGraph(IncidentState)
    g.add_node("diagnose", diagnose)
    g.add_node("gate", gate)
    g.add_node("await_approval", await_approval)
    g.add_node("close", close)
    g.add_edge(START, "diagnose")
    g.add_edge("diagnose", "gate")
    g.add_conditional_edges("gate", route, {"await_approval": "await_approval", "close": "close"})
    g.add_edge("await_approval", "close")
    g.add_edge("close", END)
    return g.compile(checkpointer=checkpointer)
