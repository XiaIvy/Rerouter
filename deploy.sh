#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-your-gcp-project-id}"
IMAGE_NAME="${IMAGE_NAME:-gcr.io/$PROJECT_ID/rerouter}"
REGION="${REGION:-us-central1}"
SERVICE_NAME="${SERVICE_NAME:-rerouter}"

required_vars=(
  SHOPIFY_ACCESS_TOKEN
  SHOPIFY_SHARED_SECRET
  SHOPIFY_STORE_DOMAIN
  MAIN_LOCATION_ID
  HOLD_RULES_SHEET_URL
)

for var_name in "${required_vars[@]}"; do
  if [ -z "${!var_name:-}" ]; then
    echo "Missing required environment variable: $var_name"
    echo "Load your .env file first or export the variable in your shell."
    exit 1
  fi
done

env_vars=(
  "SHOPIFY_ACCESS_TOKEN=${SHOPIFY_ACCESS_TOKEN}"
  "SHOPIFY_SHARED_SECRET=${SHOPIFY_SHARED_SECRET}"
  "SHOPIFY_STORE_DOMAIN=${SHOPIFY_STORE_DOMAIN}"
  "MAIN_LOCATION_ID=${MAIN_LOCATION_ID}"
  "HOLD_RULES_SHEET_URL=${HOLD_RULES_SHEET_URL}"
  "PIP_SYSTEM_CERTS=1"
)

optional_vars=(
  GOOGLE_SHEET_CREDENTIALS_JSON
  SPECIAL_HANDLING_ORDER_TAG
  HOLD_ORDER_TAG
  SKIP_ORDER_TAG
  PRODUCT_TAG_KEYWORDS
  PROCESSED_ORDERS_COLLECTION
)

for var_name in "${optional_vars[@]}"; do
  if [ -n "${!var_name:-}" ]; then
    env_vars+=("${var_name}=${!var_name}")
  fi
done

echo "Building and pushing image for linux/amd64..."
docker buildx build --platform linux/amd64 -t "$IMAGE_NAME" --push .

echo "Deploying to Google Cloud Run..."
gcloud run deploy "$SERVICE_NAME" \
  --image "$IMAGE_NAME" \
  --platform managed \
  --region "$REGION" \
  --allow-unauthenticated \
  --memory 4096Mi \
  --concurrency=10 \
  --timeout 300s \
  --set-env-vars "$(IFS=,; echo "${env_vars[*]}")"

echo
echo "Deployment finished."

LIVE_URL="$(gcloud run services describe "$SERVICE_NAME" --platform managed --region "$REGION" --format='value(status.url)')"
echo "Webhook endpoint:"
echo "$LIVE_URL/webhook/order-create"

