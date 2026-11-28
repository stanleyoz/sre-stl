#!/usr/bin/env bash
# One-time setup: service accounts, roles, database, registry. Idempotent; safe to rerun.
# Grants on the TARGET project are read-only (monitoring.viewer, run.viewer, logging.viewer).
set -euo pipefail
P=${SRE_PROJECT:-sre-stl-tradepass}
T=${TARGET_PROJECT:-tradepass-xprize}
R=${REGION:-us-central1}
INSTANCE=${SQL_INSTANCE:-sre-stl-pg}

for sa in sre-agent sre-gateway sre-monitor; do
  gcloud iam service-accounts describe "$sa@$P.iam.gserviceaccount.com" --project "$P" >/dev/null 2>&1 \
    || gcloud iam service-accounts create "$sa" --project "$P" --display-name "SRE-STL $sa"
done
AGENT=sre-agent@$P.iam.gserviceaccount.com
GATEWAY=sre-gateway@$P.iam.gserviceaccount.com
MONITOR=sre-monitor@$P.iam.gserviceaccount.com

bind() { gcloud projects add-iam-policy-binding "$1" --member "serviceAccount:$2" --role "$3" --condition=None -q >/dev/null; echo "  $2 -> $3 on $1"; }

# In SRE-STL's own project
for sa in $AGENT $GATEWAY $MONITOR; do bind "$P" "$sa" roles/cloudsql.client; done
bind "$P" "$AGENT" roles/aiplatform.user
for sa in $GATEWAY $MONITOR; do
  bind "$P" "$sa" roles/bigquery.dataEditor
  bind "$P" "$sa" roles/bigquery.jobUser
done
for sa in $AGENT $GATEWAY $MONITOR; do
  gcloud secrets add-iam-policy-binding sre-db-password --project "$P" --member "serviceAccount:$sa" \
    --role roles/secretmanager.secretAccessor -q >/dev/null
done

# On the target: read-only, and only for the gateway and the monitor. The agent gets nothing.
for sa in $GATEWAY $MONITOR; do
  bind "$T" "$sa" roles/monitoring.viewer
  bind "$T" "$sa" roles/run.viewer
  bind "$T" "$sa" roles/logging.viewer
done

gcloud sql databases describe sre --instance "$INSTANCE" --project "$P" >/dev/null 2>&1 \
  || gcloud sql databases create sre --instance "$INSTANCE" --project "$P"
gcloud artifacts repositories describe sre-stl --location "$R" --project "$P" >/dev/null 2>&1 \
  || gcloud artifacts repositories create sre-stl --repository-format docker --location "$R" --project "$P"
echo "IAM and resources ready."
