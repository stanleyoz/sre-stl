"""sre-agent: incident intake, approvals and the operator page. Private (Cloud Run IAM).

Its identity (sre-agent@) has no access to the target project at all: it reads
TradePass only through the gateway's tools.
"""

import base64
import html
import json
import os
import threading
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from pydantic import BaseModel

from sre_stl.agent.gateway_client import GatewayClient
from sre_stl.agent.graph import build_graph
from sre_stl.agent.status_panel import render as render_status
from sre_stl.evidence.store import Store

MODEL = os.environ.get("SRE_MODEL", "gemini-3.8-flash")
C_MAX = float(os.environ.get("SRE_C_MAX", "1.0"))

store = Store()
store.setup()
checkpointer = PostgresSaver(store.pool)
checkpointer.setup()
llm = ChatGoogleGenerativeAI(model=MODEL, vertexai=True, project=os.environ.get("SRE_PROJECT", "sre-stl-tradepass"),
                             location=os.environ.get("SRE_LOCATION", "global"), temperature=0)
gateway = GatewayClient(os.environ["SRE_GATEWAY_URL"])
graph = build_graph(llm, gateway, store, checkpointer, c_max=C_MAX, model_name=MODEL)
_running: set[str] = set()
_lock = threading.Lock()

app = FastAPI(title="sre-agent")


def _run(incident_id: str, payload):
    """Run or resume one incident's thread; one runner per incident at a time."""
    with _lock:
        if incident_id in _running:
            return
        _running.add(incident_id)
    try:
        graph.invoke(payload, {"configurable": {"thread_id": incident_id}})
    except Exception:
        traceback.print_exc()
    finally:
        with _lock:
            _running.discard(incident_id)


class IncidentIn(BaseModel):
    signature: str
    kind: str
    trigger: dict = {}


@app.get("/ping")
def ping():
    return {"ok": True, "model": MODEL}


@app.post("/incident")
def incident(i: IncidentIn):
    # Runs inside the request: Cloud Run throttles CPU after a response, so no background work.
    iid, new = store.open_or_attach(i.signature, i.kind, i.trigger)
    if iid and new:
        _run(iid, {"incident_id": iid, "kind": i.kind, "signature": i.signature, "trigger": i.trigger})
    return {"incident_id": iid, "new": new, "cooldown": iid is None,
            "status": (store.incident(iid) or {}).get("status") if iid else None}


@app.post("/sweep")
def sweep():
    """Resume incidents whose run stopped (crash, restart, timeout) from their last checkpoint."""
    resumed = []
    for inc in store.stalled(120):
        cfg = {"configurable": {"thread_id": inc["id"]}}
        snap = graph.get_state(cfg)
        if snap.next and not snap.interrupts:
            _run(inc["id"], None)  # None = continue from the checkpoint
            resumed.append(inc["id"])
        elif not snap.next and not snap.values:
            _run(inc["id"], {"incident_id": inc["id"], "kind": inc["kind"],
                             "signature": inc["signature"], "trigger": inc["trigger"] or {}})
            resumed.append(inc["id"])
    return {"resumed": resumed}


def _caller(request: Request) -> str:
    """The approver's email, from the ID token Cloud Run has already verified (IAM invoker)."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            body = auth.split()[1].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            return claims.get("email") or claims.get("sub") or "unknown"
        except Exception:
            pass
    return "unknown"


def _answer(incident_id: str, verdict: str, request: Request):
    inc = store.incident(incident_id)
    if not inc or inc["status"] != "awaiting_approval":
        return RedirectResponse("/", status_code=303)
    decisions = store.decisions_for(incident_id)
    action_hash = decisions[-1]["action_hash"] if decisions else ""
    who = _caller(request)
    store.record_approval(incident_id, action_hash, who, verdict)
    _run(incident_id, Command(resume={"verdict": verdict, "approver": who}))
    return RedirectResponse("/", status_code=303)


@app.post("/approve/{incident_id}")
def approve(incident_id: str, request: Request):
    return _answer(incident_id, "approve", request)


@app.post("/reject/{incident_id}")
def reject(incident_id: str, request: Request):
    return _answer(incident_id, "reject", request)


@app.get("/api/status")
def api_status():
    row = store.get_status()
    return {"updated": row["updated"] if row else None, "monitor": row["data"] if row else None,
            "counts": store.counts(), "cost_24h": store.cost_24h(), "c_max": C_MAX, "model": MODEL}


@app.get("/api/incidents")
def api_incidents():
    return [{**i, "decisions": [d["row"] for d in store.decisions_for(i["id"])]} for i in store.incidents(50)]


# ---------------- operator page ----------------

CSS = """
:root{--bg:#f7f7f5;--fg:#1d1d1b;--muted:#6b6b66;--card:#fff;--line:#e4e2dc;--ok:#1f7a4d;--warn:#a86400;--bad:#b3261e;--accent:#2d4f9e}
@media (prefers-color-scheme: dark){:root{--bg:#141413;--fg:#ecebe6;--muted:#9a998f;--card:#1e1e1c;--line:#33322e;--ok:#5cc28f;--warn:#e0a548;--bad:#f0857c;--accent:#8fa8ec}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px}h1{font-size:20px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 20px}
.inc{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 14px}
.row{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline}.k{color:var(--muted);font-size:12px}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid currentColor}
.L3,.ok{color:var(--ok)}.L2,.adapted{color:var(--accent)}.L1,.alarm,.unavailable{color:var(--warn)}.REFUSE,.violated{color:var(--bad)}.NONE{color:var(--muted)}
table{width:100%;border-collapse:collapse;margin-top:8px;font-size:13px}td,th{text-align:left;padding:4px 6px;border-top:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}code{font-size:12px}.expl{margin:8px 0 0}form{display:inline}button{font:inherit;padding:4px 12px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button.go{border-color:var(--ok);color:var(--ok)}button.no{border-color:var(--bad);color:var(--bad)}.scroll{overflow-x:auto}
"""


def _fmt(x):
    return "" if x is None else (f"{x:.3f}" if isinstance(x, float) else html.escape(str(x)))


def _verdicts(items):
    return " ".join(f'<span class="pill {html.escape(v["status"])}" title="{html.escape(v.get("formula") or "")}">'
                    f'{html.escape(v["id"])} {html.escape(v["status"])}'
                    f'{"" if v.get("rho") is None else " ρ=" + format(v["rho"], ".2f")}</span>' for v in items)


@app.get("/", response_class=HTMLResponse)
def operator_page():
    parts = []
    for inc in store.incidents(30):
        rows = []
        for d in store.decisions_for(inc["id"]):
            r = d["row"]
            rows.append(
                f"<tr><td>{r['step']}</td><td><code>{html.escape(r['action'])} {html.escape(json.dumps(r['params']))}</code></td>"
                f"<td><span class='pill {r['level']}'>{r['level']}</span>{' would execute' if r.get('would_execute') else ''}</td>"
                f"<td>{_verdicts(r.get('guards', []))}</td><td>{_verdicts(r.get('premises', []))}</td>"
                f"<td>{'<br>'.join(html.escape(x) for x in r.get('reasons', []))}</td></tr>")
        last = store.decisions_for(inc["id"])
        expl = html.escape(last[0]["row"].get("explanation", "")) if last else ""
        buttons = ""
        if inc["status"] == "awaiting_approval":
            buttons = (f"<form method=post action='/approve/{inc['id']}'><button class=go>Approve</button></form> "
                       f"<form method=post action='/reject/{inc['id']}'><button class=no>Reject</button></form>")
        parts.append(
            f"<section class=inc><div class=row><strong>{html.escape(inc['kind'])}</strong>"
            f"<span class=k>{html.escape(inc['id'])}</span><span class=k>opened {inc['opened']:%Y-%m-%d %H:%M} UTC</span>"
            f"<span class=k>seen {inc['sightings']}×</span><span class='pill'>{html.escape(inc['status'])}</span>"
            f"{'<span class=k>outcome: ' + html.escape(inc['outcome']) + '</span>' if inc['outcome'] else ''} {buttons}</div>"
            f"<p class=expl>{expl}</p>"
            f"<div class=scroll><table><tr><th>step</th><th>proposal</th><th>level</th><th>guards</th><th>premises</th><th>reasons</th></tr>"
            f"{''.join(rows)}</table></div></section>")
    body = "".join(parts) or "<p class=sub>No incidents yet.</p>"
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>SRE-STL operator</title><style>{CSS}</style></head><body><main><h1>SRE-STL operator</h1>"
            f"<p class=sub>TradePass · shadow mode: the gateway judges every proposal against the STL contract and executes nothing.</p>"
            f"{render_status(store.get_status(), store.counts(), store.cost_24h(), C_MAX, MODEL)}"
            f"{body}</main></body></html>")
