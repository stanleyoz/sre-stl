# SRE-STL

**STL runtime assurance for an autonomous SRE agent on Google Cloud Run.** A research artefact. It's live in shadow mode on [TradePass](https://tradepass.tinylab.ai), a production exam-prep app.

An LLM agent watches a live service and proposes fixes: promote a canary, roll back a bad revision, re-run a failed job. It never acts itself. Every proposal goes to a deterministic **gateway** that holds an **assume–guarantee contract in Signal Temporal Logic (STL)**:

- **Guards** are temporal rules an action must satisfy, for example:
  - "at most 3 changes an hour";
  - "the canary's 5xx rate matched the baseline for 20 minutes";
  - "no full promotion without an approval in the last 30 minutes".
- **Premises** are what must be true of the world for those rules to mean anything:
  - telemetry is fresh and complete;
  - there's enough evidence;
  - the rollback target is healthy;
  - nobody else is changing the service.

  Each premise has a card written in advance, with its blind spots.

The gateway rebuilds its own picture of the system for every proposal and evaluates the contract (RTAMT). It turns the robustness margins and premise states into an autonomy level:

| Level | Meaning |
|---|---|
| refuse | a guard is violated |
| L1 | recommend only: a premise is in alarm |
| L2 | a person approves |
| L3 | act unattended |

Every decision goes to an evidence record.

## How it's built

The agentic architecture follows the production framework of Ed Donner's course *AI FDE: The Forward Deployed Engineer & Agentic AI Architect*. That course builds UnderCover, a claims platform on AWS; this project moves the same patterns to Google Cloud:

- **Durable execution:** one LangGraph thread per incident, checkpointed in Cloud SQL Postgres, surviving restarts, with `interrupt()` for human approval and idempotent decisions.
- **A gateway the agent can't route around:** the agent's service account has *no* access to the target. Only the gateway and the monitor can read it, and nothing can change it in the pilot. This was verified with Google's IAM Policy Troubleshooter.
- **Graded autonomy, evaluations, evidence:** robustness-graded L1/L2/L3, and a BigQuery record with the contract's hash and the commit in every row.

The safety method is from my research on runtime assurance for safety layers with assume–guarantee contracts in STL. This project carries it from a robot's safety layer to an LLM agent operating cloud infrastructure. *It isn't affiliated with or endorsed by the course or its author.*

```
Scheduler (5 min) → sre-monitor (read-only) → sre-agent (LangGraph + Gemini, no target access)
                                                   │ proposes
                                                   ▼
                              sre-gateway (STL contract, premises, autonomy level; actuation off)
                                                   │
                                     Postgres (incidents, checkpoints) + BigQuery (evidence)
```

## Read

- [`docs/DESIGN.md`](docs/DESIGN.md): the full design, including the course mapping (§3), the framework (§4), the contract (§9), evaluation (§11) and research questions (§14).
- [`docs/SPEC.md`](docs/SPEC.md) and [`docs/PLAN.md`](docs/PLAN.md): the pilot's brief and plan, FDE style.
- [`packs/tradepass/contract.yaml`](packs/tradepass/contract.yaml) and [`PREMISE_CARDS.md`](packs/tradepass/PREMISE_CARDS.md): the contract.
- [`docs/STATUS.md`](docs/STATUS.md): what's live, how to run it, findings.

Licence: Apache-2.0 for code (DESIGN D7).
