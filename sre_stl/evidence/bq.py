"""BigQuery evidence record (DESIGN §13): snapshots, premise states, decisions, sidecars.

Rows are written with insertId set to their key, so a retried write doesn't
duplicate. JSON-shaped fields are stored as JSON strings for simplicity.
"""

import json
import os
import time

from google.cloud import bigquery

DATASET = os.environ.get("SRE_BQ_DATASET", "sre_evidence")

TABLES = {
    "snapshots": [
        ("time", "TIMESTAMP"), ("key", "STRING"), ("contract_hash", "STRING"), ("summary", "STRING"),
    ],
    "premise_states": [
        ("time", "TIMESTAMP"), ("key", "STRING"), ("premise", "STRING"), ("subject", "STRING"),
        ("status", "STRING"), ("rho", "FLOAT"), ("formula", "STRING"), ("contract_hash", "STRING"),
    ],
    "decisions": [
        ("time", "TIMESTAMP"), ("key", "STRING"), ("incident_id", "STRING"), ("step", "INTEGER"),
        ("action", "STRING"), ("params", "STRING"), ("action_hash", "STRING"), ("level", "STRING"),
        ("would_execute", "BOOLEAN"), ("executed", "BOOLEAN"), ("min_margin", "FLOAT"),
        ("reasons", "STRING"), ("guards", "STRING"), ("premises", "STRING"),
        ("constants_in_effect", "STRING"), ("signals_last", "STRING"), ("explanation", "STRING"),
        ("approval", "STRING"), ("obs_age_s", "FLOAT"), ("decision_ms", "FLOAT"),
        ("contract_hash", "STRING"), ("commit", "STRING"),
    ],
    "sidecars": [
        ("time", "TIMESTAMP"), ("contract_hash", "STRING"), ("contract_version", "STRING"),
        ("commit", "STRING"), ("contract_text", "STRING"), ("cards_text", "STRING"),
    ],
}


class Evidence:
    def __init__(self, project: str | None = None):
        self.client = bigquery.Client(project=project or os.environ.get("SRE_PROJECT", "sre-stl-tradepass"))
        self.ds = f"{self.client.project}.{DATASET}"

    def ensure(self) -> None:
        self.client.create_dataset(bigquery.Dataset(self.ds), exists_ok=True)
        for name, cols in TABLES.items():
            schema = [bigquery.SchemaField(c, t) for c, t in cols]
            table = bigquery.Table(f"{self.ds}.{name}", schema=schema)
            table.time_partitioning = bigquery.TimePartitioning(field="time")
            self.client.create_table(table, exists_ok=True)

    def write(self, table: str, rows: list[dict]) -> None:
        if not rows:
            return
        columns = {c for c, _ in TABLES[table]}
        out, ids = [], []
        for r in rows:
            r = dict(r)
            r.setdefault("time", time.time())
            ids.append(r.get("key"))
            r = {k: v for k, v in r.items() if k in columns}  # only the table's declared fields
            for k, v in list(r.items()):
                if isinstance(v, (dict, list)):
                    r[k] = json.dumps(v, default=str)
            out.append(r)
        errors = self.client.insert_rows_json(f"{self.ds}.{table}", out, row_ids=ids)
        if errors:
            raise RuntimeError(f"BigQuery insert into {table} failed: {errors[:2]}")

    def sidecar(self, loaded, commit: str) -> None:
        q = (f"select count(*) as n from `{self.ds}.sidecars` where contract_hash = @h and commit = @c")
        job = self.client.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("h", "STRING", loaded.hash),
            bigquery.ScalarQueryParameter("c", "STRING", commit)]))
        if next(iter(job.result())).n:
            return
        self.write("sidecars", [{
            "key": f"{loaded.hash}:{commit}", "contract_hash": loaded.hash,
            "contract_version": loaded.contract.version, "commit": commit,
            "contract_text": (loaded.path / "contract.yaml").read_text(), "cards_text": loaded.cards_text,
        }])
