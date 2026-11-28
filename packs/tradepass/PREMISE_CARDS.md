# TradePass premise cards (pilot)

Written 2026-11-29, before the pilot's first run, in the template of `METHOD_GUIDE.md`. Each card states what must be true of the world for the contract's requirements to be enforceable on TradePass, how the gateway sees a departure, and what it can't see. The linter (`sre-stl lint packs/tradepass`) refuses a contract whose cards miss a field.

Constants are those in `contract.yaml` v0.1.0. The pilot runs in shadow: "stop" means the decision is capped at L1 (recommend only).

## P1 Telemetry delay

| Field | Value |
|---|---|
| Premise | Cloud Monitoring request-count points for `tradepass` arrive within τ_m = 240 s of the requests they count |
| Diagnostic | `metric_age / tau_m <= 1`, where `metric_age` is the age of the newest raw request-count point across the service's revisions, measured by the gateway at decision time |
| Detection delay | At most one monitor period (5 min) for the monitor's record; none for a gateway decision, which measures the age itself |
| Blind spots | Points that arrive on time but with wrong values; a delay that grows slowly while staying under τ_m; on a quiet service, no requests means no new points, so `metric_age` grows without any fault (shows up as a false alarm, not a miss) |
| Entry into enforcement | Sets R5's hold window: hold_eff = hold + ⌈(metric_age − τ_m)/60⌉ steps |
| On alarm | Adapt while metric_age ≤ 2τ_m (lengthen R5's hold); beyond 2τ_m, stop |
| Diagnostic unavailable | No points at all in the horizon: stop |
| Claimable in transition | Between a delay starting and the alarm, R5 can be judged on evidence up to τ_m old: at most one canary step on stale evidence |
| Evidence | `metric_age`, `hold_eff`, `P1_rho` in the decision row |

## P2 Telemetry completeness

| Field | Value |
|---|---|
| Premise | Every revision that serves traffic has a request-count series with no gap longer than g_max = 10 steps |
| Diagnostic | `metric_gap / g_max <= 1`, where `metric_gap` is the longest run of empty steps in the serving revision's series within the horizon, counted only while the revision had traffic assigned |
| Detection delay | g_max steps (10 min) after a gap starts |
| Blind spots | Series present but aggregated over the wrong window; a revision whose traffic is non-zero but receives no requests (low traffic looks like a gap) |
| Entry into enforcement | Gates R5 and R3: a comparison over a gappy series isn't trusted |
| On alarm | Stop |
| Diagnostic unavailable | The monitoring API fails: stop |
| Claimable in transition | For up to g_max steps a gap is indistinguishable from no traffic; R5 may compare over a series with a gap of up to 10 steps |
| Evidence | `metric_gap`, `P2_rho` |

## P4 Known-good rollback target

| Field | Value |
|---|---|
| Premise | The revision chosen as a rollback target serves correctly now |
| Diagnostic | `probe_ok_target >= 0.5`: the target's tag URL answered `GET /` with 200 and a page containing "TradePass" within the last 10 minutes. (`/healthz` can't be used: Cloud Run's frontend reserves it and returns 404, found on 2026-11-29; TradePass's own `/healthz` route has never been reachable) |
| Detection delay | One probe (a few seconds), run by the monitor every 5 minutes |
| Blind spots | `GET /` exercises Firestore reads and page rendering but not Stripe, Vertex AI, sign-in or any write, so a revision broken in a real feature passes; failures that appear only under production load; a revision without a tag can't be probed at all |
| Entry into enforcement | Sets which revisions are admissible as `rollback` targets |
| On alarm | Stop (no rollback to that target; the agent may propose another) |
| Diagnostic unavailable | Target has no tag URL or the probe can't run: L2, a person decides |
| Claimable in transition | Nothing is claimed for a target never probed |
| Evidence | `probe_ok_target`, the probe's time and status code, `P4_rho` |

## P6 Enough evidence

| Field | Value |
|---|---|
| Premise | The canary comparison rests on enough evidence: at least n_min = 200 requests to the candidate in the hold window, or a passing probe of its tag URL |
| Diagnostic | `n_c_hold / n_min >= 1 or probe_ok_c >= 0.5` |
| Detection delay | None; evaluated at decision time |
| Blind spots | The probe path (`GET /`) covers a small part of the product, so "probe passed" is weak evidence; 200 requests can still miss a feature used rarely; TradePass's canaries normally get no organic traffic at all, so in practice this premise rests on the probe; *(added 2026-11-29, after the first runs)* SRE-STL's own probes are counted as requests by Cloud Monitoring (about 12 per candidate per hour), so `n_c_hold` overstates organic evidence |
| Entry into enforcement | Decides whether R5's verdict can be trusted at all: with no requests, R5 passes vacuously, and this premise is what says so |
| On alarm | Stop |
| Diagnostic unavailable | Monitoring or probe unavailable: stop |
| Claimable in transition | Nothing beyond what the probe shows |
| Evidence | `n_c_hold`, `probe_ok_c`, `P6_rho` |

## P9 Monitoring alive

| Field | Value |
|---|---|
| Premise | `sre-monitor` is running on its 5-minute schedule |
| Diagnostic | `monitor_age / hb_max <= 1`, from the heartbeat row the monitor writes at the end of each run (hb_max = 900 s, three periods) |
| Detection delay | Up to hb_max after the monitor stops |
| Blind spots | The monitor runs but records wrong values; the heartbeat table itself unavailable (handled as unavailable). An alert outside SRE-STL (DESIGN §9.2) isn't in the pilot, so if gateway and monitor both stop, nothing notices |
| Entry into enforcement | Global: applies to every action |
| On alarm | Stop |
| Diagnostic unavailable | No heartbeat row: stop |
| Claimable in transition | Decisions within hb_max of the monitor stopping rest on signals up to hb_max old (R7 still bounds the gateway's own snapshot) |
| Evidence | `monitor_age`, `P9_rho` |

## P10 Single writer

| Field | Value |
|---|---|
| Premise | Only the gateway changes the `tradepass` service while the agent is working: no manual `gcloud` deploy or traffic change, no deploy script |
| Diagnostic | `historically[0:horizon](foreign_writes <= 0.5)`, where `foreign_writes` marks steps with an Admin Activity audit-log entry updating or replacing the service by any principal other than `sre-gateway@` |
| Detection delay | Audit-log ingestion, usually under a minute, plus the time to the next decision |
| Blind spots | A change made between the audit-log read and the decision; changes to things the service depends on (Firestore indexes, secrets, Stripe settings) that aren't updates to the service |
| Entry into enforcement | Global: applies to every action. In shadow it also marks the record so human changes are visible next to the agent's proposals |
| On alarm | Stop: any human change in the last hour caps decisions at L1. TradePass deploys often, so this premise will alarm often, and that's intended |
| Diagnostic unavailable | Logging API fails: stop |
| Claimable in transition | A decision taken in the seconds between a human change and its audit-log entry is judged on a picture the human just changed |
| Evidence | `foreign_writes`, the principals and times of the entries, `P10_rho` |
