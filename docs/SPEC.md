# The pilot: STL assurance watching TradePass, in shadow

From TradePass operations.

## Where we're heading

TradePass runs on an agent fleet with a human as the exception handler. Our reliability loop is the weakest part of that. A watchdog reads the error logs once a day, our canary revisions wait for someone to promote them by hand, and a job can fail for days before anyone notices (it happened on 2026-08-04).

We want an SRE agent that runs this loop for us: it notices, diagnoses, proposes the fix and, once it has earned it, carries the fix out. We'll only give an agent that power if every action it takes is held to rules we wrote down in advance. That includes rules about time ("no more than three changes an hour", "a canary must look healthy for twenty minutes before it's promoted"), and the assumptions those rules depend on ("our metrics are fresh", "nobody else is changing traffic"). Those rules are a contract in Signal Temporal Logic, as set out in `docs/DESIGN.md`.

The pilot puts all of this on our live service **in shadow**. The agent watches production, proposes what it would do, and the gateway judges each proposal against the contract and records the verdict. **Nothing is executed, and SRE-STL gets no write access to TradePass.** We'll judge the pilot by its record.

## What we want

1. **A record of what TradePass is doing.** Every 5 minutes, record from `tradepass-xprize`:
   - for each revision of the `tradepass` service: request counts by response class, the 5xx rate and p95 latency;
   - the traffic split as it actually is;
   - the state of each Cloud Run job and the time of its last success;
   - the age of the newest metric point, and any gaps;
   - any change to the service made by anyone other than SRE-STL;
   - a `/healthz` check of each tagged revision newer than the one serving.

   Keep it in BigQuery, in SRE-STL's own project, `sre-stl-tradepass`.

2. **Our contract, written down before it's used.** The contract lives in `packs/tradepass/`:
   - `contract.yaml` holds the signals, the actions and their tiers, the requirements and the premises.
   - `PREMISE_CARDS.md` holds a card for each premise, in the template of `METHOD_GUIDE.md`, written *before* the pilot first runs.

   For the pilot it covers:
   - guards R1 (action budget), R2 (approval before a full promotion), R4 (no flapping), R5 (canary evidence), R7 (fresh evidence) and R9 (agent spend);
   - R6 (the service stays up), judged on our uptime check, which is our ground truth;
   - premises P1 (telemetry delay), P2 (completeness), P4 (known-good target), P6 (enough evidence), P9 (monitoring alive) and P10 (single writer).

   A linter refuses a contract with a requirement that names no premise, or a premise card with no blind spots, no response to an alarm, or no rule for when its diagnostic has no data.

3. **Incidents the agent works.** When the record shows one of the following, the agent opens an incident:
   - a canary waiting for promotion;
   - a serving revision with a raised error rate;
   - a failed or stale job;
   - a premise in alarm.

   Rules:
   - One incident per kind of problem at a time: a second sighting joins the open incident.
   - An incident survives a restart and carries on from where it got to.
   - Nothing is proposed or recorded twice.

4. **An agent that proposes, never acts.** The agent uses Gemini on Vertex AI. It:
   - reads TradePass only through the gateway's tools;
   - can ask the gateway how a proposal would be judged before it makes one;
   - proposes at most one action per step, with a plain explanation.

   For the pilot it sees no raw log text, only numbers and states, so nothing a customer wrote can reach it.

5. **A gateway that decides.** The gateway is plain code with no model in it. For each proposal it:
   - builds its own fresh picture of TradePass;
   - checks the contract's guards and premises;
   - sets the autonomy level: refuse, recommend only, needs approval, or would act;
   - records the decision.

   With actuation off, it executes nothing whatever the verdict. It holds read-only access to TradePass and nothing else.

6. **Approvals that wait.** A proposal that needs approval waits, keeping everything the agent worked out. On the operator page I can approve or reject it. Either way the incident carries on from where it stopped. In shadow, an approval records "would have executed", along with who approved and when.

7. **An evidence record for every decision.** Each gateway decision is one row in BigQuery. It records:
   - the proposal, and the gateway's own signals and the premise bounds in effect;
   - the robustness of every guard and diagnostic;
   - the autonomy level, any approval, and whether anything executed (always "no" in shadow);
   - the contract's hash and the commit it ran.

8. **An operator page.** A private page lists the open and closed incidents, each decision with its robustness values and premise states, and the approvals waiting. Only people with access to the project can open it.

9. **Security we can show.**
   - The agent's service account has no access to `tradepass-xprize` at all.
   - The gateway's and the monitor's accounts can only read it.
   - Secrets are in Secret Manager.
   - Nothing in SRE-STL can change TradePass.

10. **Cost.** The pilot should cost under about US$20 a month at our volume, with a spending limit on the agent's model calls (R9).

## How we'll check it

- Tests cover:
  - the STL guards' semantics on hand-made traces;
  - the linter, on a contract with each kind of gap;
  - the mapping from verdicts to autonomy levels;
  - the incident lock and idempotency;
  - an incident that resumes from Postgres after the agent is stopped mid-way.
- After deployment, the first scheduled runs record real TradePass signals and premise states in BigQuery.
- The revisions waiting for promotion (`00134-fex`, `00135-men`, `00137-tex` at the time of writing) open a canary incident. The gateway's verdict, with robustness values, appears on the operator page and in the evidence record.
- Using the agent's service account to read or change `tradepass-xprize` fails.

## Not in the pilot

Executing any action (phase 2 onward), fault injection, Model Armor (no raw text reaches the agent yet), Cloud Tasks timed waits (there are no actions to verify yet), the diagnosis judge, the improver, falsification, and a second target.
