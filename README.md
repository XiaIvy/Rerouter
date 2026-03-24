# Shopify Order Rerouter

This is a Shopify webhook service that reroutes fulfillment orders when inventory is unavailable at the assigned location. Internal naming has been generalized and only the minimum publishable files are included. Replace with your own requirements as needed. 

## What It Does

When Shopify sends an order-create webhook, the service:

- verifies the webhook signature
- fetches the order and fulfillment orders from Shopify
- applies Google Sheet driven tag rules
- prevents duplicate processing with Firestore
- skips old or excluded orders
- checks inventory across locations
- reroutes line items or full fulfillment orders when stock is unavailable
- falls back to a primary location when needed


## Shopify Note

This codebase is based on the legacy Shopify app/authentication approach. To move to Shopify's newest app model, update the credentials and authentication flow to the current Shopify method before production use. For more on how to do this check the other projects posted. 

## Environment Variables

Copy the example file and provide your own values:

```bash
cp .env.example .env
```

Required variables:

- `SHOPIFY_ACCESS_TOKEN`
- `SHOPIFY_SHARED_SECRET`
- `SHOPIFY_STORE_DOMAIN`
- `MAIN_LOCATION_ID`
- `HOLD_RULES_SHEET_URL`
- `GOOGLE_SHEET_CREDENTIALS_JSON`

Optional genericization variables:

- `SPECIAL_HANDLING_ORDER_TAG`
- `HOLD_ORDER_TAG`
- `SKIP_ORDER_TAG`
- `PRODUCT_TAG_KEYWORDS`
- `PROCESSED_ORDERS_COLLECTION`

## Local Run

```bash
pip install -r requirements.txt
python webhook_server.py
```

Webhook path:

```text
/webhook/order-create
```

## Deployment

`deploy.sh` expects secrets to be provided from your shell or secret management flow rather than hardcoded into the script.

