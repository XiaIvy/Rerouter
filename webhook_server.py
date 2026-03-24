import os
import hmac
import hashlib
import base64
import json
from flask import Flask, request, abort
from dotenv import load_dotenv
from main import reroute_based_on_inventory

load_dotenv()
SHARED_SECRET = os.getenv("SHOPIFY_SHARED_SECRET")

if not SHARED_SECRET:
    raise ValueError("Missing SHOPIFY_SHARED_SECRET environment variable.")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024


def verify_webhook(data, hmac_header):
    if not hmac_header:
        print("Missing HMAC header")
        return False

    digest = hmac.new(SHARED_SECRET.encode("utf-8"), data, hashlib.sha256).digest()
    calculated_hmac = base64.b64encode(digest).decode()
    return hmac.compare_digest(calculated_hmac, hmac_header)


@app.route("/webhook/order-create", methods=["POST"])
def order_created():
    raw_data = request.get_data()
    hmac_header = request.headers.get("X-Shopify-Hmac-Sha256")

    if not verify_webhook(raw_data, hmac_header):
        return abort(401)

    try:
        order = json.loads(raw_data)
        order_id = order.get("id")

        if not order_id:
            return "Missing order_id", 400

        reroute_based_on_inventory(order_id)
        return "OK", 200

    except Exception as exc:
        print(f"Error processing webhook: {exc}")
        return "Internal Server Error", 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)

