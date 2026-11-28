from datetime import datetime, timezone

from sre_stl.agent.status_panel import health, render

NOW = 1_800_000_000.0


def row(age_s: float, **over) -> dict:
    data = {
        "time": NOW - age_s, "duration_s": 30.1, "commit": "abc1234",
        "contract": {"pack": "tradepass", "version": "0.1.0", "hash": "h"},
        "serving": "tradepass-00132-roq", "candidates": ["tradepass-00137-tex"],
        "requests_60m": {"tradepass-00132-roq": 80.0, "tradepass-00137-tex": 2.0},
        "errors5xx_60m": {"tradepass-00132-roq": 1.0},
        "metric_age_s": 40, "metric_gap_steps": 0.0, "uptime_fraction_60m": 1.0, "foreign_writes_60m": [],
        "probes": {"tradepass-00137-tex": {"ok": True, "status": 200, "ms": 800}},
        "jobs": {"tradepass-watchdog": {"status": "succeeded", "last_success_h": 4.2}},
        "premises": [{"id": "P1", "subject": None, "status": "ok", "rho": 0.8},
                     {"id": "P6", "subject": "tradepass-00137-tex", "status": "ok", "rho": 0.5}],
        "triggers": ["canary_ready:tradepass"], "errors": {},
    }
    data.update(over)
    return {"updated": datetime.fromtimestamp(NOW - age_s, tz=timezone.utc), "data": data}


def test_healthy_when_fresh_and_no_alarms():
    assert health(row(60), NOW)[0] == "Healthy"


def test_stale_monitor_is_reported():
    assert health(row(1000), NOW)[0] == "Monitor stale"


def test_standing_premise_alarm_or_source_error_degrades():
    alarm = row(60, premises=[{"id": "P10", "subject": None, "status": "alarm", "rho": -0.5}])
    label, _, reasons = health(alarm, NOW)
    assert label == "Degraded" and "P10 alarm" in reasons
    assert health(row(60, errors={"monitoring": "boom"}), NOW)[0] == "Degraded"


def test_per_revision_premise_alarm_does_not_degrade_the_system():
    r = row(60, premises=[{"id": "P6", "subject": "tradepass-00137-tex", "status": "alarm", "rho": -0.5}])
    assert health(r, NOW)[0] == "Healthy"


def test_no_data_yet():
    assert health(None, NOW)[0] == "No data yet"


def test_render_contains_the_essentials():
    out = render(row(60), {"open": 0, "awaiting": 1, "closed_24h": 2, "decisions_24h": 3, "executed_ever": 0},
                 0.0123, 1.0, "gemini-3.8-flash", now=NOW)
    for text in ("Healthy", "00132-roq", "5xx 1.2%", "1 awaiting approval", "executed ever: 0",
                 "$0.012", "probe ok", "watchdog: succeeded", "commit abc1234", "canary_ready:tradepass"):
        assert text in out, text
