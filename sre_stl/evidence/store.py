"""Postgres: incidents (with the per-signature lock), decisions (idempotent), approvals, usage, heartbeat.

The same database holds LangGraph's checkpoints (in its own tables).
"""

import json
import os
import time
import uuid

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA = """
create table if not exists incidents (
  id text primary key,
  signature text not null,
  kind text not null,
  status text not null default 'open',          -- open | awaiting_approval | closed
  opened timestamptz not null default now(),
  updated timestamptz not null default now(),
  closed timestamptz,
  sightings int not null default 1,
  trigger jsonb,
  outcome text,
  summary text
);
create unique index if not exists incidents_one_open_per_signature
  on incidents(signature) where status <> 'closed';
create table if not exists decisions (
  key text primary key,
  incident_id text,
  created timestamptz not null default now(),
  step int,
  action text,
  params jsonb,
  action_hash text,
  level text,
  would_execute boolean,
  executed boolean not null default false,
  row jsonb
);
create table if not exists approvals (
  id bigserial primary key,
  incident_id text,
  action_hash text,
  approver text,
  verdict text,
  created timestamptz not null default now()
);
create table if not exists usage (
  id bigserial primary key,
  created timestamptz not null default now(),
  incident_id text,
  model text,
  input_tokens int,
  output_tokens int,
  cost_usd double precision
);
create table if not exists executed (
  id bigserial primary key,
  created timestamptz not null default now(),
  action text,
  params jsonb
);
create table if not exists heartbeat (component text primary key, last timestamptz not null);
create table if not exists monitor_status (id int primary key, updated timestamptz not null, data jsonb not null);
"""

# How long after an incident closes before the same signature may open again.
COOLDOWN_S = {"canary_ready": 12 * 3600, "job_unhealthy": 6 * 3600, "bad_serving": 1800, "premise_alarm": 3600}


def dsn_from_env() -> str:
    if os.environ.get("SRE_DB_DSN"):
        return os.environ["SRE_DB_DSN"]
    host = os.environ.get("SRE_DB_HOST", "/cloudsql/sre-stl-tradepass:us-central1:sre-stl-pg")
    name = os.environ.get("SRE_DB_NAME", "sre")
    user = os.environ.get("SRE_DB_USER", "postgres")
    pw = os.environ.get("SRE_DB_PASSWORD", "")
    return f"host={host} dbname={name} user={user} password={pw}"


class Store:
    def __init__(self, dsn: str | None = None, max_size: int = 4):
        self.pool = ConnectionPool(
            dsn or dsn_from_env(), min_size=1, max_size=max_size, open=True,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )

    def setup(self) -> None:
        with self.pool.connection() as c:  # one statement at a time: the pool prepares every query
            for stmt in (s.strip() for s in SCHEMA.split(";")):
                if stmt:
                    c.execute(stmt)

    # ---- incidents ----
    def open_or_attach(self, signature: str, kind: str, trigger: dict) -> tuple[str | None, bool]:
        """Open an incident for this signature, or attach to the open one. (None, False) during cooldown."""
        with self.pool.connection() as c:
            row = c.execute(
                "update incidents set sightings = sightings + 1, updated = now() "
                "where signature = %s and status <> 'closed' returning id", (signature,)).fetchone()
            if row:
                return row["id"], False
            recent = c.execute(
                "select 1 from incidents where signature = %s and status = 'closed' "
                "and closed > now() - make_interval(secs => %s) limit 1",
                (signature, COOLDOWN_S.get(kind, 3600))).fetchone()
            if recent:
                return None, False
            new_id = f"inc-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            row = c.execute(
                "insert into incidents (id, signature, kind, trigger) values (%s, %s, %s, %s) "
                "on conflict (signature) where status <> 'closed' do update set sightings = incidents.sightings + 1 "
                "returning id, (xmax = 0) as inserted",
                (new_id, signature, kind, json.dumps(trigger))).fetchone()
            return row["id"], bool(row["inserted"])

    def set_status(self, incident_id: str, status: str, outcome: str | None = None, summary: str | None = None):
        with self.pool.connection() as c:
            c.execute(
                "update incidents set status = %s, updated = now(), "
                "closed = case when %s = 'closed' then now() else closed end, "
                "outcome = coalesce(%s, outcome), summary = coalesce(%s, summary) where id = %s",
                (status, status, outcome, summary, incident_id))

    def incident(self, incident_id: str) -> dict | None:
        with self.pool.connection() as c:
            return c.execute("select * from incidents where id = %s", (incident_id,)).fetchone()

    def incidents(self, limit: int = 50) -> list[dict]:
        with self.pool.connection() as c:
            return c.execute("select * from incidents order by opened desc limit %s", (limit,)).fetchall()

    def stalled(self, older_than_s: int = 120) -> list[dict]:
        """Open incidents not waiting for a person, untouched for a while: candidates to resume."""
        with self.pool.connection() as c:
            return c.execute(
                "select * from incidents where status = 'open' and updated < now() - make_interval(secs => %s)",
                (older_than_s,)).fetchall()

    def touch(self, incident_id: str) -> None:
        with self.pool.connection() as c:
            c.execute("update incidents set updated = now() where id = %s", (incident_id,))

    # ---- decisions ----
    def decision(self, key: str) -> dict | None:
        with self.pool.connection() as c:
            return c.execute("select * from decisions where key = %s", (key,)).fetchone()

    def record_decision(self, key: str, incident_id: str, step: int, action: str, params: dict,
                        action_hash: str, level: str, would_execute: bool, row: dict) -> bool:
        """Insert once per idempotency key. Returns False if the key was already recorded."""
        with self.pool.connection() as c:
            r = c.execute(
                "insert into decisions (key, incident_id, step, action, params, action_hash, level, would_execute, row) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (key) do nothing returning key",
                (key, incident_id, step, action, json.dumps(params), action_hash, level, would_execute,
                 json.dumps(row, default=str))).fetchone()
            return r is not None

    def decisions_for(self, incident_id: str) -> list[dict]:
        with self.pool.connection() as c:
            return c.execute("select * from decisions where incident_id = %s order by created", (incident_id,)).fetchall()

    # ---- approvals, usage, executed, heartbeat ----
    def record_approval(self, incident_id: str, action_hash: str, approver: str, verdict: str) -> None:
        with self.pool.connection() as c:
            c.execute("insert into approvals (incident_id, action_hash, approver, verdict) values (%s, %s, %s, %s)",
                      (incident_id, action_hash, approver, verdict))

    def approvals(self, since_s: int = 3600) -> list[dict]:
        with self.pool.connection() as c:
            return c.execute(
                "select * from approvals where verdict = 'approve' and created > now() - make_interval(secs => %s)",
                (since_s,)).fetchall()

    def record_usage(self, incident_id: str, model: str, tin: int, tout: int, cost: float) -> None:
        with self.pool.connection() as c:
            c.execute("insert into usage (incident_id, model, input_tokens, output_tokens, cost_usd) "
                      "values (%s, %s, %s, %s, %s)", (incident_id, model, tin, tout, cost))

    def cost_24h(self) -> float:
        with self.pool.connection() as c:
            r = c.execute("select coalesce(sum(cost_usd), 0) as s from usage where created > now() - interval '24 hours'").fetchone()
            return float(r["s"])

    def executed(self, since_s: int = 3600 * 2) -> list[dict]:
        with self.pool.connection() as c:
            return c.execute("select * from executed where created > now() - make_interval(secs => %s)", (since_s,)).fetchall()

    def beat(self, component: str) -> None:
        with self.pool.connection() as c:
            c.execute("insert into heartbeat values (%s, now()) on conflict (component) do update set last = now()",
                      (component,))

    def put_status(self, data: dict) -> None:
        """The monitor's latest picture, for the operator page (the agent can't read the target)."""
        with self.pool.connection() as c:
            c.execute("insert into monitor_status values (1, now(), %s) "
                      "on conflict (id) do update set updated = now(), data = excluded.data",
                      (json.dumps(data, default=str),))

    def get_status(self) -> dict | None:
        with self.pool.connection() as c:
            return c.execute("select updated, data from monitor_status where id = 1").fetchone()

    def counts(self) -> dict:
        with self.pool.connection() as c:
            r = c.execute(
                "select count(*) filter (where status = 'open') as open, "
                "count(*) filter (where status = 'awaiting_approval') as awaiting, "
                "count(*) filter (where status = 'closed' and closed > now() - interval '24 hours') as closed_24h, "
                "(select count(*) from decisions where created > now() - interval '24 hours') as decisions_24h, "
                "(select count(*) from decisions where executed) as executed_ever "
                "from incidents").fetchone()
            return dict(r)

    def last_beat(self, component: str) -> float | None:
        with self.pool.connection() as c:
            r = c.execute("select last from heartbeat where component = %s", (component,)).fetchone()
            return r["last"].timestamp() if r else None
