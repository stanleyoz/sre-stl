"""The operator page's status panel: is SRE-STL healthy, and what does it see right now?

Built only from what the monitor wrote to Postgres and the agent's own records:
the agent's identity can't read the target project.
"""

import html
import time

MONITOR_STALE_S = 900  # P9's hb_max: three missed 5-minute runs

PANEL_CSS = """
.status{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 18px}
.status h2{font-size:15px;margin:0}.health{font-size:13px;font-weight:700;padding:2px 10px;border-radius:999px;border:1px solid currentColor}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:12px 0}
.tile{border:1px solid var(--line);border-radius:8px;padding:8px 10px}.tile .v{font-size:18px;font-weight:600}
.tile .k{display:block}.muted{color:var(--muted)}.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.status table{margin-top:4px}
"""


def _age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    s = int(seconds)
    return f"{s}s ago" if s < 120 else (f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago")


def health(status_row: dict | None, now: float) -> tuple[str, str, list[str]]:
    """(label, css class, reasons). Down if the monitor is stale; degraded on alarms or source errors."""
    if not status_row:
        return "No data yet", "L1", ["the monitor hasn't reported yet"]
    data, age = status_row["data"], now - status_row["updated"].timestamp()
    if age > MONITOR_STALE_S:
        return "Monitor stale", "REFUSE", [f"last monitor report {_age(age)} (P9 bound {MONITOR_STALE_S}s)"]
    reasons = [f"source error: {k}" for k in (data.get("errors") or {})]
    reasons += [f"{p['id']} {p['status']}" for p in data.get("premises", [])
                if p["subject"] is None and p["status"] != "ok"]
    return ("Degraded", "L1", reasons) if reasons else ("Healthy", "ok", [])


def render(status_row: dict | None, counts: dict, cost_24h: float, c_max: float, model: str,
           now: float | None = None) -> str:
    now = time.time() if now is None else now
    label, cls, reasons = health(status_row, now)
    e = html.escape
    if not status_row:
        return (f"<section class=status><div class=row><h2>SRE-STL status</h2>"
                f"<span class='health {cls}'>{e(label)}</span></div></section>")
    d = status_row["data"]
    age = now - status_row["updated"].timestamp()
    serving = d.get("serving") or "unknown"
    req, err = d.get("requests_60m", {}), d.get("errors5xx_60m", {})
    n_s, e_s = req.get(serving, 0), err.get(serving, 0)
    rate = f"{100 * e_s / n_s:.1f}%" if n_s else "n/a"
    uptime = d.get("uptime_fraction_60m")
    tiles = [
        ("Monitor", _age(age), f"run took {d.get('duration_s', '?')}s"),
        ("Serving", serving.replace("tradepass-", ""), f"{int(n_s)} req, 5xx {rate} (60 min)"),
        ("Uptime check", "n/a" if uptime is None else f"{100 * uptime:.0f}%", "last 60 min (ground truth)"),
        ("Metric age", f"{d.get('metric_age_s')}s", f"longest gap {d.get('metric_gap_steps')} min"),
        ("Incidents", f"{counts.get('open', 0) + counts.get('awaiting', 0)} open",
         f"{counts.get('awaiting', 0)} awaiting approval · {counts.get('closed_24h', 0)} closed 24 h"),
        ("Decisions", f"{counts.get('decisions_24h', 0)} in 24 h", f"executed ever: {counts.get('executed_ever', 0)} (shadow)"),
        ("Model spend", f"${cost_24h:.3f}", f"24 h, cap ${c_max:.2f} (R9) · {model}"),
    ]
    tile_html = "".join(f"<div class=tile><span class='k muted'>{e(k)}</span><div class=v>{e(str(v))}</div>"
                        f"<span class=muted>{e(sub)}</span></div>" for k, v, sub in tiles)

    def chip(p):
        rho = "" if p.get("rho") is None else f" ρ={p['rho']:.2f}"
        subj = f" · {p['subject'].replace('tradepass-', '')}" if p.get("subject") else ""
        return f"<span class='pill {e(p['status'])}'>{e(p['id'])}{e(subj)} {e(p['status'])}{rho}</span>"

    standing = [p for p in d.get("premises", []) if p["subject"] is None]
    per_rev = [p for p in d.get("premises", []) if p["subject"] is not None]
    probes = d.get("probes", {})
    cand_rows = "".join(
        f"<tr><td>{e(c)}</td><td>{int(req.get(c, 0))}</td>"
        f"<td><span class='pill {'ok' if probes.get(c, {}).get('ok') else 'alarm'}'>"
        f"{'probe ok' if probes.get(c, {}).get('ok') else 'probe failed'}</span> "
        f"<span class=muted>{probes.get(c, {}).get('ms', '')} ms</span></td></tr>" for c in d.get("candidates", []))
    jobs = "".join(
        f"<span class='pill {'ok' if v.get('status') == 'succeeded' else 'alarm'}'>{e(j.replace('tradepass-', ''))}: "
        f"{e(str(v.get('status')))}, ok {e(str(v.get('last_success_h')))} h ago</span>" for j, v in d.get("jobs", {}).items())
    foreign = d.get("foreign_writes_60m") or []
    c = d.get("contract", {})
    return (
        f"<style>{PANEL_CSS}</style><section class=status>"
        f"<div class=row><h2>SRE-STL status</h2><span class='health {cls}'>{e(label)}</span>"
        f"{''.join(f'<span class=muted>{e(r)}</span>' for r in reasons)}</div>"
        f"<div class=grid>{tile_html}</div>"
        f"<div class=k>Standing premises</div><div class=chips>{''.join(chip(p) for p in standing)}</div>"
        f"<div class=k>Waiting canaries</div><div class=scroll><table><tr><th>revision</th><th>requests 60 min</th><th>probe</th></tr>"
        f"{cand_rows or '<tr><td colspan=3 class=muted>none</td></tr>'}</table></div>"
        f"<div class=chips>{''.join(chip(p) for p in per_rev)}</div>"
        f"<div class=k>Jobs</div><div class=chips>{jobs}</div>"
        f"<div class=k>Changes to the service by others (P10, 60 min)</div>"
        f"<div class=muted>{e(', '.join(f.get('who', '?') + ' ' + f.get('method', '').rsplit('.', 1)[-1] for f in foreign)) or 'none'}</div>"
        f"<p class=muted>Contract {e(c.get('pack', ''))} v{e(c.get('version', ''))} ({e(c.get('hash', ''))}) · "
        f"commit {e(d.get('commit', ''))} · triggers this run: {e(', '.join(d.get('triggers', [])) or 'none')}"
        f"{' · source errors: ' + e(str(d.get('errors'))) if d.get('errors') else ''}</p></section>")
