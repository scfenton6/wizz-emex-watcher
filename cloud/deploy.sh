#!/usr/bin/env bash
# Deploy the watcher as a Cloud Run function triggered by Cloud Scheduler every 5 min.
# Idempotent: re-run after code/config changes to redeploy.
#
#   bash cloud/deploy.sh                 # uses the active gcloud project
#   PROJECT=my-proj REGION=europe-west1 bash cloud/deploy.sh
set -euo pipefail

PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-europe-west1}"
FUNCTION=emex-watcher
JOB=emex-watcher-every-5m
SCHEDULE="${SCHEDULE:-*/5 * * * *}"
SA_NAME=emex-watcher
SA="$SA_NAME@$PROJECT.iam.gserviceaccount.com"
BUCKET="${BUCKET:-$PROJECT-emex-watcher-state}"
# Add GMAIL_USER GMAIL_APP_PASSWORD GMAIL_TO here to enable email alerts.
SECRETS=(TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID)

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[[ -n "$PROJECT" ]] || { echo "No project: set PROJECT or run 'gcloud config set project ...'"; exit 1; }
echo "Project: $PROJECT   Region: $REGION"

gcloud services enable --project "$PROJECT" \
  cloudfunctions.googleapis.com run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com cloudscheduler.googleapis.com \
  secretmanager.googleapis.com storage.googleapis.com

if ! gcloud iam service-accounts describe "$SA" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT" --display-name "EMEX watcher"
fi

# State bucket, seeded from the repo's state.json so the switch-over doesn't re-alert.
if ! gcloud storage buckets describe "gs://$BUCKET" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://$BUCKET" --project "$PROJECT" --location "$REGION" \
    --uniform-bucket-level-access
fi
if ! gcloud storage objects describe "gs://$BUCKET/state.json" >/dev/null 2>&1; then
  gcloud storage cp "$ROOT/state.json" "gs://$BUCKET/state.json"
fi
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member "serviceAccount:$SA" --role roles/storage.objectUser >/dev/null

# Secrets: prompt for any that don't exist yet. Leave blank to skip that channel.
secret_flags=()
for name in "${SECRETS[@]}"; do
  if ! gcloud secrets describe "$name" --project "$PROJECT" >/dev/null 2>&1; then
    read -rsp "Value for $name (blank to skip): " value; echo
    [[ -z "$value" ]] && continue
    printf '%s' "$value" | gcloud secrets create "$name" --project "$PROJECT" --data-file=- >/dev/null
  fi
  gcloud secrets add-iam-policy-binding "$name" --project "$PROJECT" \
    --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor >/dev/null
  secret_flags+=("$name=$name:latest")
done

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp "$ROOT/cloud/main.py" "$ROOT/cloud/requirements.txt" "$ROOT/gh_check.py" "$ROOT/cron_config.json" "$STAGE/"

set_secrets=()
if (( ${#secret_flags[@]} )); then
  set_secrets=(--set-secrets "$(IFS=,; echo "${secret_flags[*]}")")
fi

gcloud functions deploy "$FUNCTION" --project "$PROJECT" --region "$REGION" \
  --gen2 --runtime python312 --source "$STAGE" --entry-point check \
  --trigger-http --no-allow-unauthenticated \
  --service-account "$SA" --memory 256Mi --timeout 60s --max-instances 1 \
  --set-env-vars "STATE_BUCKET=$BUCKET" "${set_secrets[@]}"

URL="$(gcloud functions describe "$FUNCTION" --project "$PROJECT" --region "$REGION" --gen2 \
  --format 'value(serviceConfig.uri)')"

gcloud run services add-iam-policy-binding "$FUNCTION" --project "$PROJECT" --region "$REGION" \
  --member "serviceAccount:$SA" --role roles/run.invoker >/dev/null

job_args=(--project "$PROJECT" --location "$REGION" --schedule "$SCHEDULE" --time-zone UTC
  --uri "$URL" --http-method POST --oidc-service-account-email "$SA" --oidc-token-audience "$URL"
  --attempt-deadline 90s)
if gcloud scheduler jobs describe "$JOB" --project "$PROJECT" --location "$REGION" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "$JOB" "${job_args[@]}"
else
  gcloud scheduler jobs create http "$JOB" "${job_args[@]}"
fi

echo
echo "Deployed. Function: $URL"
echo "  Run now:  gcloud scheduler jobs run $JOB --location $REGION --project $PROJECT"
echo "  Logs:     gcloud functions logs read $FUNCTION --region $REGION --project $PROJECT --gen2 --limit 30"
echo "  State:    gcloud storage cat gs://$BUCKET/state.json"
