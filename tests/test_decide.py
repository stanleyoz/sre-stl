"""Guards, premises and the autonomy table on hand-made traces (60 one-minute steps)."""

from pathlib import Path

import pytest

from sre_stl.contract.load import load_contract
from sre_stl.gateway.decide import decide

ROOT = Path(__file__).resolve().parents[1]
TP = load_contract(ROOT / "packs" / "tradepass")
N = 60


def const(v):
    return [float(v)] * N


def healthy(**over):
    """A trace where every guard and premise holds with room to spare."""
    s = {
        "act_count_60": const(0), "act_rollback": const(0), "approved_this": const(0),
        "reverse_shift": const(0), "err_c": const(0), "err_b": const(0), "err_s": const(0),
        "n_c_hold": const(500), "probe_ok_c": const(1), "probe_ok_target": const(1),
        "obs_age": const(30), "cost_24h": const(0.05), "metric_age": const(60),
        "metric_gap": const(0), "monitor_age": const(120), "foreign_writes": const(0),
        "uptime_ok": const(1),
    }
    s.update(over)
    return s


def g(d, rid):
    return next(v for v in d.guards if v.id == rid)


def p(d, pid):
    return next(v for v in d.premises if v.id == pid)


def test_canary_step_on_a_healthy_trace_needs_approval_by_its_tier():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy())
    assert d.level == "L2"
    assert {v.id for v in d.guards} == {"R1", "R4", "R5", "R7", "R9"}  # R2 only applies at 100%
    assert all(v.status == "ok" for v in d.guards)


def test_full_promotion_without_approval_is_refused_by_r2():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 100}, healthy())
    assert d.level == "REFUSE"
    assert g(d, "R2").status == "violated"


def test_full_promotion_with_a_recent_approval_passes_r2():
    approved = const(0)
    approved[-5] = 1.0
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 100}, healthy(approved_this=approved))
    assert g(d, "R2").status == "ok" and d.level == "L2"


def test_approval_older_than_the_window_does_not_count():
    approved = const(0)
    approved[-40] = 1.0  # 39 steps ago, window is 30
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 100}, healthy(approved_this=approved))
    assert g(d, "R2").status == "violated"


def test_r1_action_budget():
    assert g(decide(TP, "rerun_job", {"job": "j"}, healthy(act_count_60=const(2))), "R1").status == "ok"
    assert decide(TP, "rerun_job", {"job": "j"}, healthy(act_count_60=const(3))).level == "REFUSE"


def test_r4_refuses_a_reversal_inside_the_flap_window():
    rev = const(0)
    rev[-10] = 1.0
    assert decide(TP, "rollback", {"revision": "r1"}, healthy(reverse_shift=rev)).level == "REFUSE"
    old = const(0)
    old[-20] = 1.0  # outside the 15-step window
    assert g(decide(TP, "rollback", {"revision": "r1"}, healthy(reverse_shift=old)), "R4").status == "ok"


def test_r5_refuses_a_canary_worse_than_baseline_within_the_hold():
    err = const(0)
    err[-15] = 0.05  # 5% over baseline, 14 steps ago, hold is 20
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy(err_c=err))
    assert d.level == "REFUSE" and g(d, "R5").status == "violated"


def test_r5_ignores_an_excess_older_than_the_hold():
    err = const(0)
    err[-30] = 0.05
    assert g(decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy(err_c=err)), "R5").status == "ok"


def test_r7_stale_evidence_is_refused():
    assert decide(TP, "rerun_job", {"job": "j"}, healthy(obs_age=const(900))).level == "REFUSE"


def test_r9_spend_cap():
    assert decide(TP, "rerun_job", {"job": "j"}, healthy(cost_24h=const(1.5))).level == "REFUSE"


def test_unattended_tier_acts_at_l3_when_everything_holds():
    assert decide(TP, "rerun_job", {"job": "j"}, healthy()).level == "L3"


def test_p6_no_traffic_and_no_probe_caps_at_recommend_only():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10},
               healthy(n_c_hold=const(0), probe_ok_c=const(0)))
    assert g(d, "R5").status == "ok"  # vacuously: no requests, no errors
    assert p(d, "P6").status == "alarm"
    assert d.level == "L1"  # the premise is what says R5's pass can't be trusted


def test_p6_a_passing_probe_is_enough_evidence():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy(n_c_hold=const(0)))
    assert p(d, "P6").status == "ok"


def test_p1_adapts_the_hold_between_tau_and_two_tau():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy(metric_age=const(360)))
    assert p(d, "P1").status == "adapted"
    assert d.constants_in_effect["hold"] == 22  # 20 + ceil((360 - 240) / 60)
    assert "historically[0:22]" in g(d, "R5").formula


def test_p1_stops_beyond_two_tau():
    d = decide(TP, "shift_traffic", {"revision": "r2", "pct": 10}, healthy(metric_age=const(600)))
    assert p(d, "P1").status == "alarm" and d.level == "L1"


def test_p10_a_human_change_in_the_last_hour_caps_at_l1():
    fw = const(0)
    fw[-45] = 1.0
    d = decide(TP, "rerun_job", {"job": "j"}, healthy(foreign_writes=fw))
    assert p(d, "P10").status == "alarm" and d.level == "L1"


def test_p9_global_premise_applies_to_every_action():
    d = decide(TP, "rerun_job", {"job": "j"}, healthy(monitor_age=const(2000)))
    assert p(d, "P9").status == "alarm" and d.level == "L1"


def test_unavailable_guard_signal_fails_closed():
    s = healthy()
    del s["obs_age"]
    d = decide(TP, "rerun_job", {"job": "j"}, s)
    assert d.level == "REFUSE" and g(d, "R7").status == "unavailable"


def test_rollback_checks_the_premises_of_the_guarantee_it_aims_at():
    # R3 is a guarantee about rollbacks; its premise P4 (known-good target) is checked when one is proposed.
    d = decide(TP, "rollback", {"revision": "r1"}, healthy(probe_ok_target=const(0)))
    assert p(d, "P4").status == "alarm" and d.level == "L1"


def test_unavailable_p4_diagnostic_hands_the_decision_to_a_person():
    s = healthy()
    del s["probe_ok_target"]
    d = decide(TP, "rollback", {"revision": "r1"}, s)
    assert p(d, "P4").status == "unavailable" and d.level == "L2"


def test_unknown_action_is_refused():
    assert decide(TP, "delete_service", {}, healthy()).level == "REFUSE"


@pytest.mark.parametrize("over, level", [
    ({}, "L3"),
    ({"cost_24h": const(0.85)}, "L2"),   # margin 0.15 < epsilon 0.2
    ({"cost_24h": const(1.01)}, "REFUSE"),
])
def test_autonomy_table_margin(over, level):
    assert decide(TP, "rerun_job", {"job": "j"}, healthy(**over)).level == level
