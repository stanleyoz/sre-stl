# Status

**Pilot deployed 2026-11-29 (AWST); status panel added the same day: STL assurance watching TradePass in production, in shadow.** The TradePass contract is at lifecycle stage **shadow** (DESIGN §4.5) on contract v0.1.0. Nothing executes, and no SRE-STL identity can change TradePass.

## What's live

| Piece | Where | Identity | Access to `tradepass-xprize` |
|---|---|---|---|
| `sre-monitor` job, every 5 min (`sre-monitor-5min`) | Cloud Run job, `us-central1` | `sre-monitor@` | read-only (monitoring, run, logging viewer) |
| `sre-gateway` | Cloud Run service, private | `sre-gateway@` | read-only (same roles) |
| `sre-agent` + operator page | Cloud Run service, private | `sre-agent@` | **none** |
| Checkpoints, incidents, decisions | Cloud SQL `sre-stl-pg`, database `sre` | | |
| Evidence record | BigQuery `sre-stl-tradepass.sre_evidence` | | |

All of it is in the project `sre-stl-tradepass`. The code is public at [`tinylab-ai/sre-stl`](https://github.com/tinylab-ai/sre-stl) (Apache-2.0), and the deployed commit is in every decision row and sidecar.

## Checked on deployment

- 43 tests pass:
  - contract linter rules;
  - every guard and premise on both sides of its threshold;
  - the autonomy table;
  - the incident lock and cooldown, and idempotent decisions;
  - crash after the gateway recorded a decision, then resume at `gate` with the decision replayed, not repeated;
  - approve and reject.
- The first monitor run recorded a snapshot and 10 premise states. It opened a `canary_ready` incident for the three waiting revisions. The agent (`gemini-3.8-flash`) proposed `shift_traffic tradepass-00137-tex 10%`.
  - The gateway judged it on its own snapshot (evidence 2.4 s old). All guards held (R1 0.67, R4 0.5, R5 1.0, R7 0.996, R9 0.987), and so did all premises (P1 0.75, P2 1.0, P6 0.5, P9 0.97, P10 0.5).
  - The level is **L2**, because a canary shift is tier A3 with an approval ceiling. It's awaiting approval; nothing executed.
- IAM, checked with the IAM Policy Troubleshooter:
  - `sre-agent@` CANNOT_ACCESS `run.services.get` or `run.services.update` on TradePass;
  - `sre-gateway@` CAN_ACCESS `get`, CANNOT_ACCESS `update`.
- BigQuery holds the snapshot, the premise states, the decision and the contract sidecar.

## How to run it

On ae4090, in `~/projects/sre-stl`:

```bash
uv sync
uv run sre-stl lint packs/tradepass         # the contract is complete
uv run sre-stl snapshot packs/tradepass     # live read-only snapshot of TradePass (your ADC)
uv run pytest -q                            # unit tests
docker run -d --name sre-stl-testpg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16
SRE_TEST_PG="host=127.0.0.1 port=55432 dbname=postgres user=postgres password=test" uv run pytest -q   # + durable tests
./deploy/setup_iam.sh && ./deploy/deploy.sh # (re)deploy
gcloud run jobs execute sre-monitor --project sre-stl-tradepass --region us-central1 --wait   # one run now
```

Operator page (private):

```bash
sudo apt-get install google-cloud-cli-cloud-run-proxy   # once; the proxy is a separate gcloud component
gcloud run services proxy sre-agent --project sre-stl-tradepass --region us-central1 --port 8091
# then open http://localhost:8091 : incidents, decisions with robustness, Approve / Reject
# (on ae4090, port 8090 is already used by another app)
```

Read-only view without the proxy: `curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$(gcloud run services describe sre-agent --project sre-stl-tradepass --region us-central1 --format='value(status.url)')/api/incidents"`

An approval resumes the incident's LangGraph thread from its checkpoint. The gateway records a second decision with the approval (and the approver's email), and the outcome is `would_execute (shadow)`.

## Findings so far

- **Cloud Run's frontend reserves `/healthz`:** it returns 404, even on `tradepass.tinylab.ai`, so TradePass's own `/healthz` route has never been reachable. Probes use `GET /` with expected text instead, which also exercises Firestore reads. The P4/P6 cards record it.
- **The first live approval was recorded as approver "unknown".** The Cloud Run proxy sends its token in `X-Serverless-Authorization`, and only `Authorization` was read. It's fixed (both are read, checked live with `/api/whoami`), and an approval with no verified identity is now refused (P8).
- **Our own probes count as canary traffic** in Cloud Monitoring (about 12 requests per candidate per hour), which inflates P6's `n_c_hold`. It's recorded as a blind spot on the P6 card; subtracting the known probe count is a phase-1 fix.
- **TradePass canaries get no organic traffic.** P6 therefore always rests on the probe, which is weak evidence, as the card says in advance.
- **Known limits of the pilot:**
  - P9 has no alert outside SRE-STL;
  - P1 may raise false alarms in quiet periods (no requests means no points);
  - the operator page is inside `sre-agent` (DESIGN deviation);
  - the deploy is scripted `gcloud`, not Terraform.

## Cost (estimate)

- Cloud SQL `db-f1-micro`, created with no automated backups: about US$9–10 a month.
- Cloud Run, Scheduler and BigQuery: at or near free-tier levels.
- Gemini: one diagnosis per new incident, with per-kind cooldowns (canary 12 h, job 6 h, premise 1 h, bad serving 30 min).
- R9 caps the agent's model spend at US$1 per 24 h. That cost is estimated from token counts at `SRE_PRICE_IN_PER_M` / `SRE_PRICE_OUT_PER_M`; confirm against billing.

## Next

Phase 1 proper (DESIGN §16):
- Pub/Sub alert intake;
- Model Armor once raw text reaches the agent;
- the diagnosis judge;
- a week of signals to set P1, P2 and P6's constants from data;
- an alert on the heartbeat outside SRE-STL.

Then phase 2: sandbox actuation on 0%-traffic tags, after the conformance scenarios pass.
