#!/usr/bin/env bash
# Build the image and deploy sre-gateway, sre-agent, the sre-monitor job and its schedule.
# Shadow mode only: ACTUATION=off, and no identity here holds write roles on the target.
set -euo pipefail
cd "$(dirname "$0")/.."
P=${SRE_PROJECT:-sre-stl-tradepass}
R=${REGION:-us-central1}
INSTANCE_CONN="$P:$R:${SQL_INSTANCE:-sre-stl-pg}"
COMMIT=$(git rev-parse --short HEAD)
IMAGE="$R-docker.pkg.dev/$P/sre-stl/sre-stl:$COMMIT"
AGENT=sre-agent@$P.iam.gserviceaccount.com
GATEWAY=sre-gateway@$P.iam.gserviceaccount.com
MONITOR=sre-monitor@$P.iam.gserviceaccount.com
COMMON_ENV="SRE_PROJECT=$P,SRE_COMMIT=$COMMIT,SRE_PACK=packs/tradepass,SRE_GATEWAY_PRINCIPAL=$GATEWAY,SRE_DB_HOST=/cloudsql/$INSTANCE_CONN"

echo "== build $IMAGE"
gcloud builds submit --project "$P" --region "$R" --tag "$IMAGE" .

echo "== sre-gateway"
gcloud run deploy sre-gateway --project "$P" --region "$R" --image "$IMAGE" \
  --service-account "$GATEWAY" --no-allow-unauthenticated --add-cloudsql-instances "$INSTANCE_CONN" \
  --set-secrets SRE_DB_PASSWORD=sre-db-password:latest --set-env-vars "$COMMON_ENV,ACTUATION=off" \
  --command uvicorn --args "sre_stl.gateway.app:app,--host,0.0.0.0,--port,8080" \
  --memory 1Gi --cpu 1 --timeout 300 --min-instances 0 --max-instances 2 -q
GATEWAY_URL=$(gcloud run services describe sre-gateway --project "$P" --region "$R" --format 'value(status.url)')
gcloud run services add-iam-policy-binding sre-gateway --project "$P" --region "$R" \
  --member "serviceAccount:$AGENT" --role roles/run.invoker -q >/dev/null

echo "== sre-agent"
gcloud run deploy sre-agent --project "$P" --region "$R" --image "$IMAGE" \
  --service-account "$AGENT" --no-allow-unauthenticated --add-cloudsql-instances "$INSTANCE_CONN" \
  --set-secrets SRE_DB_PASSWORD=sre-db-password:latest \
  --set-env-vars "$COMMON_ENV,SRE_GATEWAY_URL=$GATEWAY_URL,SRE_MODEL=${SRE_MODEL:-gemini-3.8-flash},SRE_LOCATION=global" \
  --command uvicorn --args "sre_stl.agent.app:app,--host,0.0.0.0,--port,8080" \
  --memory 1Gi --cpu 1 --timeout 900 --min-instances 0 --max-instances 1 -q
AGENT_URL=$(gcloud run services describe sre-agent --project "$P" --region "$R" --format 'value(status.url)')
gcloud run services add-iam-policy-binding sre-agent --project "$P" --region "$R" \
  --member "serviceAccount:$MONITOR" --role roles/run.invoker -q >/dev/null

echo "== sre-monitor job"
gcloud run jobs deploy sre-monitor --project "$P" --region "$R" --image "$IMAGE" \
  --service-account "$MONITOR" --set-cloudsql-instances "$INSTANCE_CONN" \
  --set-secrets SRE_DB_PASSWORD=sre-db-password:latest --set-env-vars "$COMMON_ENV,SRE_AGENT_URL=$AGENT_URL" \
  --command python --args "-m,sre_stl.monitor.job" \
  --memory 1Gi --cpu 1 --task-timeout 900 --max-retries 0 -q
gcloud run jobs add-iam-policy-binding sre-monitor --project "$P" --region "$R" \
  --member "serviceAccount:$MONITOR" --role roles/run.invoker -q >/dev/null

echo "== schedule (every 5 minutes)"
URI="https://run.googleapis.com/v2/projects/$P/locations/$R/jobs/sre-monitor:run"
if gcloud scheduler jobs describe sre-monitor-5min --project "$P" --location "$R" >/dev/null 2>&1; then
  gcloud scheduler jobs update http sre-monitor-5min --project "$P" --location "$R" --schedule "*/5 * * * *" \
    --uri "$URI" --http-method POST --oauth-service-account-email "$MONITOR" -q >/dev/null
else
  gcloud scheduler jobs create http sre-monitor-5min --project "$P" --location "$R" --schedule "*/5 * * * *" \
    --uri "$URI" --http-method POST --oauth-service-account-email "$MONITOR" -q >/dev/null
fi
echo "Deployed $COMMIT. Gateway $GATEWAY_URL  Agent $AGENT_URL"
echo "Operator page: gcloud run services proxy sre-agent --project $P --region $R --port 8090  ->  http://localhost:8090"
