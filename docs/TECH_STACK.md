# Tech stack

| Concern | Choice | Why |
|---|---|---|
| Cloud | Google Cloud only; SRE-STL in its own project `sre-stl-tradepass`, target `tradepass-xprize` | Separate blast radius and evidence (DESIGN D1) |
| Language | Python 3.12, `uv` | As in the course |
| Agent | LangGraph 1.x, `langchain-google-genai` on Vertex AI (`vertexai=True`, location `global`) | Durable graphs with `interrupt()`; same model access TradePass uses |
| Model | `gemini-3.8-flash`, set by `SRE_MODEL` | What TradePass runs in production today |
| Checkpoints and records | Cloud SQL for PostgreSQL 16, `db-f1-micro`, database `sre`; `langgraph-checkpoint-postgres` | Durable execution (course W2D3) |
| STL | RTAMT, discrete time, past-time operators, 1-minute grid | As in the paper's safety layer |
| Evidence | BigQuery dataset `sre_evidence` (`snapshots`, `premise_states`, `decisions`, `sidecars`) | Append-only, queryable record |
| Services | Cloud Run: `sre-gateway`, `sre-agent` (private, IAM invoker only); Cloud Run job `sre-monitor` | One image, three entry points |
| Schedule | Cloud Scheduler `sre-monitor-5min`, every 5 minutes | Signals on a regular grid |
| Secrets | Secret Manager (`sre-db-password`) | Nothing in env files in the cloud |
| Identity | `sre-agent@` (no roles on the target), `sre-gateway@` and `sre-monitor@` (read-only on the target) | The gateway the agent can't route around, enforced by IAM |
| Deploy | `deploy/setup_iam.sh`, `deploy/deploy.sh` (scripted `gcloud`) | Terraform comes back in phase 2 (DESIGN D5) |
| Dev host | `ae4090`, repo `~/projects/sre-stl`, GitHub `tinylab-ai/sre-stl` (public) | |
