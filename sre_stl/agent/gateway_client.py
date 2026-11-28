"""Calls the gateway over HTTPS with a Google-signed ID token (Cloud Run IAM)."""

import time

import google.auth.transport.requests
import httpx
from google.oauth2 import id_token


class GatewayClient:
    def __init__(self, base_url: str, timeout: float = 120.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._tok, self._exp = None, 0.0

    def _headers(self) -> dict:
        if time.time() > self._exp:
            self._tok = id_token.fetch_id_token(google.auth.transport.requests.Request(), self.base)
            self._exp = time.time() + 45 * 60
        return {"Authorization": f"Bearer {self._tok}"}

    def get(self, path: str) -> dict:
        r = httpx.get(self.base + path, headers=self._headers(), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, body: dict) -> dict:
        r = httpx.post(self.base + path, json=body, headers=self._headers(), timeout=self.timeout)
        r.raise_for_status()
        return r.json()


class InProcessGateway:
    """The same interface over a Gateway object, for tests and local runs."""

    def __init__(self, gw):
        self.gw = gw

    def get(self, path: str) -> dict:
        return {"/tools/service_state": self.gw.service_state, "/tools/explain": self.gw.explain}[path]()

    def post(self, path: str, body: dict) -> dict:
        if path == "/precheck":
            return self.gw.precheck(body["action"], body.get("params", {}))
        if path == "/decide":
            return self.gw.decide(body["incident_id"], body["step"], body["action"], body.get("params", {}),
                                  body.get("explanation", ""))
        raise KeyError(path)
