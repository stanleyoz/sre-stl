"""Read-only sources on the target project: Monitoring, Run Admin, audit log, probes.

Every function here only reads. The identities that run them (sre-monitor@,
sre-gateway@) hold read-only roles on the target project and nothing else.
"""

import time

import httpx
from google.cloud import logging as gcl
from google.cloud import monitoring_v3, run_v2

REQUEST_COUNT = "run.googleapis.com/request_count"
UPTIME_PASSED = "monitoring.googleapis.com/uptime_check/check_passed"


def _interval(start: float, end: float) -> monitoring_v3.TimeInterval:
    return monitoring_v3.TimeInterval({"start_time": {"seconds": int(start)}, "end_time": {"seconds": int(end)}})


def request_counts(project: str, service: str, start: float, end: float, step_s: int):
    """Per (revision, response_code_class): list of (end_time, count) per step."""
    client = monitoring_v3.MetricServiceClient()
    agg = monitoring_v3.Aggregation({
        "alignment_period": {"seconds": step_s},
        "per_series_aligner": monitoring_v3.Aggregation.Aligner.ALIGN_SUM,
        "cross_series_reducer": monitoring_v3.Aggregation.Reducer.REDUCE_SUM,
        "group_by_fields": ["resource.label.revision_name", "metric.label.response_code_class"],
    })
    out: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for ts in client.list_time_series(request={
        "name": f"projects/{project}",
        "filter": f'metric.type="{REQUEST_COUNT}" AND resource.label.service_name="{service}"',
        "interval": _interval(start, end),
        "aggregation": agg,
    }):
        key = (ts.resource.labels["revision_name"], ts.metric.labels.get("response_code_class", ""))
        out[key] = [(p.interval.end_time.timestamp(), float(p.value.int64_value)) for p in ts.points]
    return out


def newest_point_time(project: str, service: str, lookback_s: int = 1800) -> float | None:
    """End time of the newest raw request-count point for the service (P1's diagnostic)."""
    client = monitoring_v3.MetricServiceClient()
    now = time.time()
    newest = None
    for ts in client.list_time_series(request={
        "name": f"projects/{project}",
        "filter": f'metric.type="{REQUEST_COUNT}" AND resource.label.service_name="{service}"',
        "interval": _interval(now - lookback_s, now),
        "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
    }):
        if ts.points:  # points come newest first; index, don't slice (slices are raw protobuf)
            t = ts.points[0].interval.end_time.timestamp()
            newest = t if newest is None else max(newest, t)
    return newest


def uptime_passed(project: str, check_id: str, start: float, end: float, step_s: int):
    client = monitoring_v3.MetricServiceClient()
    agg = monitoring_v3.Aggregation({
        "alignment_period": {"seconds": step_s},
        "per_series_aligner": monitoring_v3.Aggregation.Aligner.ALIGN_FRACTION_TRUE,
        "cross_series_reducer": monitoring_v3.Aggregation.Reducer.REDUCE_MEAN,
    })
    points: list[tuple[float, float]] = []
    for ts in client.list_time_series(request={
        "name": f"projects/{project}",
        "filter": f'metric.type="{UPTIME_PASSED}" AND metric.label.check_id="{check_id}"',
        "interval": _interval(start, end),
        "aggregation": agg,
    }):
        points += [(p.interval.end_time.timestamp(), float(p.value.double_value)) for p in ts.points]
    return sorted(points)


def uptime_check_id(project: str, display_name: str) -> str | None:
    client = monitoring_v3.UptimeCheckServiceClient()
    for cfg in client.list_uptime_check_configs(parent=f"projects/{project}"):
        if cfg.display_name == display_name:
            return cfg.name.rsplit("/", 1)[-1]
    return None


def service_state(project: str, region: str, service: str) -> dict:
    """Traffic as it actually is, and the service's revisions."""
    svc_name = f"projects/{project}/locations/{region}/services/{service}"
    svc = run_v2.ServicesClient().get_service(name=svc_name)
    traffic = [
        {"revision": t.revision.rsplit("/", 1)[-1], "percent": t.percent, "tag": t.tag or None, "uri": t.uri or None}
        for t in svc.traffic_statuses
    ]
    revisions = []
    for r in run_v2.RevisionsClient().list_revisions(parent=svc_name):
        ready = any(c.type_ == "Ready" and c.state == run_v2.Condition.State.CONDITION_SUCCEEDED for c in r.conditions)
        revisions.append({"revision": r.name.rsplit("/", 1)[-1], "created": r.create_time.timestamp(), "ready": ready})
    return {"traffic": traffic, "revisions": revisions, "uri": svc.uri}


def job_states(project: str, region: str, jobs: list[str]) -> dict:
    out = {}
    ex_client = run_v2.ExecutionsClient()
    for job in jobs:
        parent = f"projects/{project}/locations/{region}/jobs/{job}"
        latest, last_success = None, None
        for i, ex in enumerate(ex_client.list_executions(parent=parent)):
            done = ex.completion_time.timestamp() if ex.completion_time else None
            status = "running" if done is None else ("succeeded" if ex.succeeded_count > 0 and ex.failed_count == 0 else "failed")
            if latest is None:
                latest = {"execution": ex.name.rsplit("/", 1)[-1], "status": status,
                          "created": ex.create_time.timestamp(), "completed": done}
            if status == "succeeded" and last_success is None:
                last_success = done
            if last_success is not None or i >= 20:
                break
        out[job] = {"latest": latest, "last_success": last_success}
    return out


def foreign_writes(project: str, service: str, start: float, own_principal: str) -> list[dict]:
    """Admin Activity entries that changed the service, by anyone but the gateway (P10)."""
    client = gcl.Client(project=project)
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start))
    flt = (
        f'logName="projects/{project}/logs/cloudaudit.googleapis.com%2Factivity" '
        f'AND resource.labels.service_name="{service}" AND timestamp>="{since}" '
        'AND (protoPayload.methodName:"ReplaceService" OR protoPayload.methodName:"UpdateService" '
        'OR protoPayload.methodName:"CreateService" OR protoPayload.methodName:"DeleteService")'
    )
    out = []
    for e in client.list_entries(filter_=flt, order_by=gcl.DESCENDING, max_results=200):
        payload = e.payload or {}
        who = (payload.get("authenticationInfo") or {}).get("principalEmail", "")
        if who != own_principal:
            out.append({"time": e.timestamp.timestamp(), "who": who, "method": payload.get("methodName", "")})
    return out


PROBE_UA = "sre-stl-probe/0.1 (+read-only; github.com/tinylab-ai/sre-stl)"


def probe(uri: str, path: str = "/", expect: str | None = None, timeout: float = 8.0) -> dict:
    """GET a revision's tag URL. Note: Cloud Run's frontend reserves /healthz (returns 404)."""
    t = time.time()
    try:
        r = httpx.get(uri.rstrip("/") + path, timeout=timeout, headers={"User-Agent": PROBE_UA})
        ok = r.status_code == 200 and (expect is None or expect in r.text)
        return {"ok": ok, "status": r.status_code, "time": t, "ms": int((time.time() - t) * 1000)}
    except Exception as e:  # network errors
        return {"ok": False, "status": None, "time": t, "error": type(e).__name__}
