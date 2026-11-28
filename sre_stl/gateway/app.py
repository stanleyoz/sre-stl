"""sre-gateway: FastAPI wrapper. Private (Cloud Run IAM): only sre-agent@ may invoke it."""

import os
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from sre_stl.contract.load import load_contract
from sre_stl.evidence.bq import Evidence
from sre_stl.evidence.store import Store
from sre_stl.gateway.service import Gateway, commit_from_env

PACK = Path(os.environ.get("SRE_PACK", "packs/tradepass"))
loaded = load_contract(PACK)
store = Store()
store.setup()
evidence = Evidence()
try:
    evidence.ensure()
    evidence.sidecar(loaded, commit_from_env())
except Exception as e:  # the evidence copy must never stop the gateway from starting
    print(f"evidence setup failed: {type(e).__name__}: {e}")
gw = Gateway(loaded, store, evidence, own_principal=os.environ.get("SRE_GATEWAY_PRINCIPAL", ""),
             commit=commit_from_env(), actuation=os.environ.get("ACTUATION", "off") == "on")

app = FastAPI(title="sre-gateway")


class Proposal(BaseModel):
    action: str
    params: dict = {}


class DecideRequest(Proposal):
    incident_id: str
    step: int
    explanation: str = ""


@app.get("/ping")
def ping():
    return {"ok": True, "contract": loaded.hash, "actuation": "off"}


@app.get("/tools/explain")
def explain():
    return gw.explain()


@app.get("/tools/service_state")
def service_state():
    return gw.service_state()


@app.post("/precheck")
def precheck(p: Proposal):
    return gw.precheck(p.action, p.params)


@app.post("/decide")
def decide(r: DecideRequest):
    return gw.decide(r.incident_id, r.step, r.action, r.params, r.explanation)
