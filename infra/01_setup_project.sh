#!/usr/bin/env bash
# Week 1, step 1: set up the GCP project.
#
# What this does, in order:
#   1. Creates the project (if it doesn't exist) and links it to your billing account
#   2. Creates a budget alert
#   3. Turns on the APIs we need
#   4. Creates a read-only service account for the agents
#
# Cost: nothing here costs money by itself. Turning on an API is free;
# you only pay when you actually use the service.
#
# Usage (from the repo root, in WSL):
#   cp .env.example .env      # then fill in GCP_PROJECT_ID and BILLING_ACCOUNT_ID
#   bash infra/01_setup_project.sh

set -euo pipefail   # stop on any error, and on any unset variable

# ---------- 0. Load settings from .env ----------
if [ ! -f .env ]; then
  echo "ERROR: .env not found. Run: cp .env.example .env  and fill it in."
  exit 1
fi
set -a; source .env; set +a

# Refuse to run with empty or placeholder values.
if [ -z "${GCP_PROJECT_ID:-}" ] || [ "$GCP_PROJECT_ID" = "your-project-id" ]; then
  echo "ERROR: set GCP_PROJECT_ID in .env"; exit 1
fi
if [ -z "${BILLING_ACCOUNT_ID:-}" ] || [ "$BILLING_ACCOUNT_ID" = "XXXXXX-XXXXXX-XXXXXX" ]; then
  echo "ERROR: set BILLING_ACCOUNT_ID in .env (find it with: gcloud billing accounts list)"; exit 1
fi
GCP_REGION="${GCP_REGION:-us-central1}"
BUDGET_AMOUNT_USD="${BUDGET_AMOUNT_USD:-50}"

echo "Project: $GCP_PROJECT_ID | Region: $GCP_REGION | Budget: \$$BUDGET_AMOUNT_USD"

# ---------- 1. Project + billing ----------
if gcloud projects describe "$GCP_PROJECT_ID" >/dev/null 2>&1; then
  echo "Project already exists, skipping create."
else
  gcloud projects create "$GCP_PROJECT_ID" --name="NightWatch"
fi
gcloud config set project "$GCP_PROJECT_ID"
gcloud config set run/region "$GCP_REGION"
gcloud billing projects link "$GCP_PROJECT_ID" --billing-account="$BILLING_ACCOUNT_ID"

# ---------- 2. Budget alert ----------
# The billingbudgets API must be on before we can create a budget.
gcloud services enable billingbudgets.googleapis.com cloudbilling.googleapis.com

# Why exclude credits: during the free trial, your $300 credit cancels out the cost,
# so the "net" spend stays at $0 and an alert counting credits would never fire.
# Excluding credits makes the alert track what you're really using.
gcloud billing budgets create \
  --billing-account="$BILLING_ACCOUNT_ID" \
  --display-name="nightwatch-budget" \
  --budget-amount="${BUDGET_AMOUNT_USD}USD" \
  --filter-projects="projects/$GCP_PROJECT_ID" \
  --credit-types-treatment=exclude-all-credits \
  --threshold-rule=percent=0.25 \
  --threshold-rule=percent=0.50 \
  --threshold-rule=percent=0.90 \
  --threshold-rule=percent=1.00

# ---------- 3. APIs ----------
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  pubsub.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  logging.googleapis.com \
  monitoring.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  aiplatform.googleapis.com

# ---------- 4. Read-only service account for the investigator agents ----------
# These agents can READ logs, metrics and Cloud Run info. Nothing else.
# roles/mcp.toolUser only lets them call Google's MCP servers; what a call may read or
# change is still decided by the other roles.
# roles/aiplatform.user lets them call Gemini on Vertex AI. Those calls cost money.
# The fix-applying account (remediation) comes in Week 5, separately.
AGENT_SA_NAME="nightwatch-agents"
AGENT_SA_EMAIL="${AGENT_SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"

if gcloud iam service-accounts describe "$AGENT_SA_EMAIL" >/dev/null 2>&1; then
  echo "Service account already exists, skipping create."
else
  gcloud iam service-accounts create "$AGENT_SA_NAME" \
    --display-name="NightWatch investigator agents (read-only)"
fi

for ROLE in roles/logging.viewer roles/monitoring.viewer roles/run.viewer roles/mcp.toolUser roles/aiplatform.user; do
  gcloud projects add-iam-policy-binding "$GCP_PROJECT_ID" \
    --member="serviceAccount:${AGENT_SA_EMAIL}" \
    --role="$ROLE" \
    --condition=None >/dev/null
  echo "Granted $ROLE to $AGENT_SA_NAME"
done

echo ""
echo "Done. Check:"
echo "  gcloud services list --enabled"
echo "  gcloud billing budgets list --billing-account=$BILLING_ACCOUNT_ID"
