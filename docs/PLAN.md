# Plan: the pilot (STL assurance watching TradePass, in shadow)

Builds `docs/SPEC.md`. Design reference: `docs/DESIGN.md` v0.4. Target: deployed and running by the end of 2026-11-29 (AWST).

## What the pilot builds, in one picture

```
Cloud Scheduler (every 5 min)
   │
   ▼
sre-monitor  (Cloud Run job, SA sre-monitor@, read-only on tradepass-xprize)
   │  builds a Snapshot: per-revision metrics, traffic, jobs, metric age/gaps,
   │  foreign writes (audit log), /healthz probes of waiting tags
   │  → BigQuery: signals, premise_states, heartbeat
   │  → detects incidents → POST sre-agent /incident (OIDC)
   ▼
sre-agent  (Cloud Run service, SA sre-agent@, NO access to tradepass-xprize)
   │  LangGraph incident graph, checkpoints in Cloud SQL Postgres
   │  diagnose (Gemini 3.8 Flash + gateway read tools + contract_precheck)
   │  → propose → gate → [interrupt: await approval] → close
   │  also serves the operator page (/), approve / reject
   ▼
sre-gateway  (Cloud Run service, SA sre-gateway@, read-only on tradepass-xprize)
      plain code: fresh Snapshot → STL guards + premise diagnostics (RTAMT)
      → autonomy level → evidence row (Postgres + BigQuery)
      ACTUATION=off: executes nothing, holds no write roles anywhere on TradePass
```

## Why this shape

- **Three identities, one image.** `sre-agent@` (which runs the LLM) can't touch TradePass at all. The gateway and monitor can only read it. That's the course's gateway lesson (G5) enforced by IAM, not by convention. One container image with three entry points keeps the build to one Cloud Build step.
- **Scheduler → job instead of Pub/Sub alerts.** The pilot needs signals on a regular 5-minute grid anyway (STL is evaluated on a resampled trace). Changing TradePass's alert policies to publish to us would mean editing TradePass. Pub/Sub alert intake comes later.
- **The operator page lives inside sre-agent.** This saves a fourth service today. It's private (Cloud Run IAM), reached through `gcloud run services proxy`, and the approver's email is read from the identity token Cloud Run has already verified. *Deviation from DESIGN §6.1, to undo in phase 2.*
- **Decisions in Postgres as well as BigQuery.** Postgres gives the gateway a unique idempotency key and the operator page fast reads. BigQuery is the evidence record for analysis. Both get the same row.
- **No raw log text reaches the agent**, so R8 holds by construction and Model Armor waits until a phase lets text in.
- **Scripted `gcloud` deploy (`deploy/*.sh`) instead of Terraform today.** *Deviation from D5, which comes back in phase 2.*

## The contract for the pilot

Formulas are RTAMT discrete-time, past-time, on a 1-minute grid over the last 60 minutes; `{name}` are the contract's constants. Each guard applies to named action types and is evaluated on the hypothetical "act now" trace, as the condition that must hold when acting. Robustness is divided by the requirement's `scale`, so all margins are comparable and ε is dimensionless.

| Id | Applies to | STL (consequent) | Scale |
|---|---|---|---|
| R1 | all actions | `act_count_60 + 1 <= {max_actions}` | 1 action |
| R2 | `shift_traffic` to 100 | `once[0:{approval_window}](approved_this >= 0.5)` | 1 |
| R4 | `shift_traffic`, `rollback` | `historically[0:{flap_window}](reverse_shift <= 0.5)` | 1 |
| R5 | `shift_traffic` up | `historically[0:{hold}](err_c - err_b <= {delta}) and (n_c_hold >= {n_min} or probe_ok_c >= 0.5)` | δ |
| R7 | all actions | `obs_age <= {tau_obs}` | τ_obs |
| R9 | all LLM calls (checked by gateway on agent-service usage rows) | `cost_24h <= {c_max}` | c_max |

Premises: P1 `metric_age <= {tau_m}` (adapt to 2τ_m, then stop); P2 `metric_gap <= {g_max}`; P4 `probe_ok_target >= 0.5`; P6 `n_c_hold >= {n_min} or probe_ok_c >= 0.5`; P9 `monitor_age <= {hb_max}`; P10 `historically[0:60](foreign_writes <= 0)`. R6 (`uptime_ok`) is computed from TradePass's uptime check as ground truth, recorded but never used to decide.

Autonomy (DESIGN §10): refuse if any applicable guard ρ < 0. L1 if a relied-on premise is in alarm with response *stop*. L2 if the minimum normalised ρ < ε, or if the action's tier ceiling is L2. Otherwise up to the tier's ceiling. `executed` is always false in shadow.

## Steps

**A. Repository and delivery docs** (~20 min)
- `pyproject.toml` (uv, Python 3.12), package `sre_stl/`, `tests/`, `packs/`, `deploy/`, `Dockerfile`.
- Docs: `SPEC.md`, `PLAN.md`, `TECH_STACK.md`, `CODE_STANDARDS.md`, `PROCESS.md`, `STATUS.md`.
- Private GitHub repo `stanleyoz/sre-stl`, pushed from ae4090.

**B. Contract and linter** (~45 min)
- `sre_stl/contract/`: Pydantic schema, loader (with constants substitution and a contract hash), linter.
- CLI: `uv run sre-stl lint packs/tradepass`.
- `packs/tradepass/contract.yaml` and `PREMISE_CARDS.md` (all six premise cards, written first), plus `packs/_dummy/`.
- Tests: one failing contract per lint rule.

**C. STL engine and decision logic** (~60 min)
- `sre_stl/stl/`: resample a Snapshot to a 1-minute grid with piecewise-constant hold, append the hypothetical action, evaluate with RTAMT, normalise.
- `sre_stl/gateway/decide.py`: guards, premises (including P1's adapt), autonomy level.
- Tests: hand-made traces for every guard and premise, both sides of each threshold, and the autonomy table.

**D. Signals** (~60 min)
- `sre_stl/signals/`: Cloud Monitoring (per-revision request count by class, latency), Run Admin (traffic, revisions, job executions), Cloud Logging audit (`foreign_writes`: updates to `tradepass` by anyone but `sre-gateway@`), `/healthz` probes of tagged revisions newer than serving, uptime check results.
- Run once from ae4090 against `tradepass-xprize` to check the real values.

**E. Gateway, evidence and agent** (~90 min)
- `sre_stl/evidence/`: Postgres tables (`incidents` with a partial unique index on open signatures, `decisions` with a unique idempotency key, `usage`, `heartbeat`) and the BigQuery writer (dataset `sre_evidence`: `signals`, `premise_states`, `decisions`, `sidecars`).
- `sre_stl/gateway/app.py` (FastAPI): read tools, `/precheck`, `/decide`.
- `sre_stl/agent/`: LangGraph graph with `PostgresSaver`; nodes diagnose → propose → gate → await_approval (`interrupt`) → close; tools call the gateway with OIDC; spend cap.
- `sre_stl/agent/app.py`: `/incident`, `/approve/{id}`, `/reject/{id}`, the operator page.
- Tests:
  - the incident lock;
  - idempotent `/decide`;
  - resume after a crash: run against a local Postgres in Docker, stop the graph after `gate`, restart, check it resumes at `await_approval` without a second decision.

**F. Deploy** (~60 min)
- `deploy/` scripts:
  - Artifact Registry and Cloud Build;
  - three service accounts and their roles (read-only roles on `tradepass-xprize`: `monitoring.viewer`, `run.viewer`, `logging.viewer`);
  - the database and user on `sre-stl-pg`;
  - the BigQuery dataset;
  - two services and one job;
  - Scheduler every 5 minutes.
- Checks:
  - the first scheduled runs write rows;
  - the canary incident appears;
  - `sre-agent@` is denied when reading `tradepass-xprize`.

**G. Status, post** (~30 min)
- `STATUS.md` with how to run, what's live, and costs.
- A LinkedIn post draft for you to post.

## Risks and how I'll handle them

- **RTAMT robustness of boolean signals is coarse.** Booleans are encoded as 0/1 and compared with 0.5, so their margins are ±0.5. That's acceptable for guards whose scale is 1.
- **Low traffic makes `err_c` meaningless.** That's what P6 is for: the canary incident will lean on the `/healthz` probe, and the record will show it.
- **`gemini-3.8-flash` availability in the new project.** It's checked at step E. `SRE_MODEL` can be overridden.
- **Cloud SQL is still provisioning** at the time of writing. Nothing before step E needs it.
- **Probing TradePass.** `/healthz` only, on at most 4 tagged revisions every 5 minutes: under 1,200 requests a day, with no side effects.

## Cost (estimate)

- Cloud SQL db-f1-micro: about US$9–10/month. I created it with no automated backups, which is acceptable for shadow-mode research data.
- Cloud Run, Scheduler and BigQuery: at or near free-tier levels at this volume.
- Gemini: only on new incidents, so cents a day.
