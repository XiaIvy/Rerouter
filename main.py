import os
import re
import time
import certifi
import gspread
import requests
import threading
import urllib3
from datetime import datetime, timezone
from dotenv import load_dotenv
from google.cloud import firestore
from oauth2client.service_account import ServiceAccountCredentials

cache_lock = threading.Lock()

requests.packages.urllib3.util.ssl_.DEFAULT_CAFILE = certifi.where()
urllib3.util.ssl_.DEFAULT_CAFILE = certifi.where()

load_dotenv()

ACCESS_TOKEN = os.getenv("SHOPIFY_ACCESS_TOKEN")
STORE = os.getenv("SHOPIFY_STORE_DOMAIN", "").strip().replace("https://", "").replace("/", "")
PRIMARY_LOCATION_ID = os.getenv("MAIN_LOCATION_ID")
HOLD_RULES_SHEET_URL = os.getenv("HOLD_RULES_SHEET_URL")
SHEET_CREDS_PATH = os.getenv("GOOGLE_SHEET_CREDENTIALS_JSON")
PROCESSED_ORDERS_COLLECTION = os.getenv("PROCESSED_ORDERS_COLLECTION", "processed_orders")

SPECIAL_HANDLING_ORDER_TAG = os.getenv("SPECIAL_HANDLING_ORDER_TAG", "SPECIAL_HANDLING")
HOLD_ORDER_TAG = os.getenv("HOLD_ORDER_TAG", "HOLD")
SKIP_ORDER_TAG = os.getenv("SKIP_ORDER_TAG", "POS")
PRODUCT_TAG_KEYWORDS = [
    keyword.strip().lower()
    for keyword in os.getenv("PRODUCT_TAG_KEYWORDS", "custom,logo,name").split(",")
    if keyword.strip()
]

ENFORCE_ORDER_AGE_LIMIT = True
API_VERSION = "2024-04"
CACHE_TTL_SECONDS = 420

headers = {
    "X-Shopify-Access-Token": ACCESS_TOKEN,
    "Content-Type": "application/json",
}

firestore_client = firestore.Client()
dedup_collection = firestore_client.collection(PROCESSED_ORDERS_COLLECTION)

cached_rows = []
last_fetched_timestamp = 0


def already_processed(order_id):
    doc = dedup_collection.document(str(order_id)).get()
    if doc.exists:
        print(f"Duplicate webhook for order {order_id}; skipping.")
        return True
    return False


def mark_as_processed(order_id):
    dedup_collection.document(str(order_id)).set(
        {"timestamp": firestore.SERVER_TIMESTAMP},
        merge=True,
    )


def fetch_order(order_id):
    if not STORE or not ACCESS_TOKEN:
        print("Missing SHOPIFY_STORE_DOMAIN or SHOPIFY_ACCESS_TOKEN environment variable.")
        return None

    url = f"https://{STORE}/admin/api/{API_VERSION}/orders/{order_id}.json"

    for attempt in range(3):
        try:
            res = requests.get(url, headers=headers)
            if res.status_code == 200:
                return res.json().get("order")

            if res.status_code in [429, 500, 502, 503, 504]:
                time.sleep(2 ** attempt)
                continue

            print(f"Permanent order fetch error: {res.status_code}")
            return None
        except Exception as exc:
            print(f"Order fetch failed: {exc}")
            time.sleep(2 ** attempt)

    return None


def fetch_fulfillment_orders(order_id):
    url = f"https://{STORE}/admin/api/{API_VERSION}/orders/{order_id}/fulfillment_orders.json"

    for attempt in range(3):
        try:
            res = requests.get(url, headers=headers)
            if res.status_code == 200:
                return res.json().get("fulfillment_orders", [])

            if res.status_code in [429, 500, 502, 503, 504]:
                time.sleep(2 ** attempt)
                continue

            print(f"Permanent fulfillment order fetch error: {res.status_code}")
            return []
        except Exception as exc:
            print(f"Fulfillment order fetch failed: {exc}")
            time.sleep(2 ** attempt)

    return []


def fetch_inventory_levels(inventory_item_id):
    url = f"https://{STORE}/admin/api/{API_VERSION}/inventory_levels.json?inventory_item_ids={inventory_item_id}"
    res = requests.get(url, headers=headers)
    return res.json().get("inventory_levels", []) if res.status_code == 200 else []


def fetch_product_tags(product_id):
    url = f"https://{STORE}/admin/api/{API_VERSION}/products/{product_id}.json"
    try:
        res = requests.get(url, headers=headers)
        if res.status_code == 200:
            return res.json().get("product", {}).get("tags", "")
    except Exception as exc:
        print(f"Error fetching product {product_id}: {exc}")
    return ""


def move_line_items(fo_id, location_id, items, assigned_location):
    if location_id == assigned_location:
        return

    url = f"https://{STORE}/admin/api/{API_VERSION}/fulfillment_orders/{fo_id}/move.json"
    payload = {
        "fulfillment_order": {
            "new_location_id": int(location_id),
            "fulfillment_order_line_items": items,
        }
    }
    res = requests.post(url, headers=headers, json=payload)
    if res.status_code != 200:
        print(f"Failed to move fulfillment order {fo_id}: {res.status_code}")


def get_pickup_location(order):
    for line in order.get("shipping_lines", []):
        if line.get("method_type") == "pickup":
            return line.get("pickup_location_id") or line.get("location_id")
    return None


def build_variant_to_product_map(order):
    mapping = {}
    for item in order.get("line_items", []):
        variant_id = item.get("variant_id")
        product_id = item.get("product_id")
        if variant_id and product_id:
            mapping[variant_id] = product_id
    return mapping


def normalize_tag(tag):
    if not tag:
        return ""
    return re.sub(r"[^\w]", "", tag.lower().replace("–", "-").replace("—", "-").replace("\u00A0", " "))


def get_cached_sheet_rows(sheet):
    global cached_rows, last_fetched_timestamp
    now = time.time()

    with cache_lock:
        if now - last_fetched_timestamp < CACHE_TTL_SECONDS:
            return cached_rows.copy()

    for attempt in range(3):
        try:
            raw_rows = sheet.get_all_records()
            cleaned = [{k.strip(): v for k, v in row.items()} for row in raw_rows]
            with cache_lock:
                cached_rows = cleaned
                last_fetched_timestamp = now
            return cleaned
        except Exception as exc:
            if "INTERNAL" in str(exc) or "UNAVAILABLE" in str(exc):
                time.sleep(2 ** attempt)
                continue
            raise

    return []


def apply_tags_from_sheet(order):
    order_id = order.get("id")
    existing_tags = order.get("tags", "")

    scope = [
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = ServiceAccountCredentials.from_json_keyfile_name(SHEET_CREDS_PATH, scope)
    client = gspread.authorize(creds)
    sheet = client.open_by_url(HOLD_RULES_SHEET_URL).sheet1
    rows = get_cached_sheet_rows(sheet)

    existing_tag_list = existing_tags.split(",") if existing_tags else []
    order_tags = existing_tags.split(",") if existing_tags else []

    normalized_order_tags = [normalize_tag(tag) for tag in order_tags]
    normalized_existing = [normalize_tag(tag) for tag in existing_tag_list]
    added_tags = []

    for row in rows:
        keyword = str(row.get("Tag Keyword", "")).strip()
        new_tag = str(row.get("ADD Tag", "")).strip()
        status = str(row.get("Status", "")).strip().upper()

        if not keyword or not new_tag or status != "ON":
            continue

        if normalize_tag(keyword) in normalized_order_tags and normalize_tag(new_tag) not in normalized_existing:
            added_tags.append(new_tag)

    if not added_tags:
        return

    final_tags = existing_tags.split(", ") if existing_tags else []
    final_tags.extend(added_tags)
    final_tag_string = ", ".join(sorted(set(final_tags)))

    update_url = f"https://{STORE}/admin/api/{API_VERSION}/orders/{order_id}.json"
    payload = {
        "order": {
            "id": order_id,
            "tags": final_tag_string,
        }
    }

    res = requests.put(update_url, headers=headers, json=payload)
    if res.status_code != 200:
        print(f"Failed to update tags for order {order_id}: {res.status_code}")


def reroute_based_on_inventory(order_id):
    if already_processed(order_id):
        return

    time.sleep(10)

    order = fetch_order(order_id)
    if not order:
        mark_as_processed(order_id)
        return

    try:
        apply_tags_from_sheet(order)
    except Exception as exc:
        print(f"Sheet-driven tagging failed: {exc}")

    time.sleep(4)

    for attempt in range(3):
        order = fetch_order(order_id)
        if order:
            break
        time.sleep(2)
    else:
        mark_as_processed(order_id)
        return

    variant_product_map = build_variant_to_product_map(order)

    if ENFORCE_ORDER_AGE_LIMIT:
        created_at = order.get("created_at")
        if created_at:
            try:
                created_time = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%S%z")
                now = datetime.now(timezone.utc)
                if (now - created_time).total_seconds() / 60 > 5:
                    mark_as_processed(order_id)
                    return
            except Exception:
                mark_as_processed(order_id)
                return

    tags = order.get("tags", "") or ""

    if SKIP_ORDER_TAG in tags:
        mark_as_processed(order_id)
        return

    fulfillment_orders = fetch_fulfillment_orders(order_id)
    if not fulfillment_orders:
        time.sleep(5)
        fulfillment_orders = fetch_fulfillment_orders(order_id)

    if not fulfillment_orders:
        mark_as_processed(order_id)
        return

    pickup_location_id = get_pickup_location(order)

    has_hold = HOLD_ORDER_TAG in tags
    has_special_handling = SPECIAL_HANDLING_ORDER_TAG in tags
    reroute_line_items_to_primary = set()

    if has_special_handling:
        for fo in fulfillment_orders:
            for item in fo.get("line_items", []):
                variant_id = item.get("variant_id")
                product_id = variant_product_map.get(variant_id)
                if not product_id:
                    continue

                tag_string = (fetch_product_tags(product_id) or "").lower()
                if any(keyword in tag_string for keyword in PRODUCT_TAG_KEYWORDS):
                    reroute_line_items_to_primary.add(item["id"])

    for fo in fulfillment_orders:
        fo_id = fo["id"]
        line_items = fo.get("line_items", [])
        destination = fo.get("destination", {}) or {}
        method_type = destination.get("method_type", "")
        assigned_location = fo.get("assigned_location", {}).get("location_id")
        to_move = []

        if has_hold:
            for item in line_items:
                if assigned_location != int(PRIMARY_LOCATION_ID):
                    to_move.append({"id": item["id"], "quantity": item["quantity"]})

            if to_move:
                move_line_items(fo_id, PRIMARY_LOCATION_ID, to_move, assigned_location)

            mark_as_processed(order_id)
            continue

        for item in line_items:
            item_id = item["id"]

            if item_id in reroute_line_items_to_primary:
                if assigned_location != int(PRIMARY_LOCATION_ID):
                    to_move.append({"id": item_id, "quantity": item["quantity"]})
                continue

            inventory_item_id = item["inventory_item_id"]
            quantity = item["quantity"]
            inventory = fetch_inventory_levels(inventory_item_id)

            current_stock = next((lvl for lvl in inventory if lvl["location_id"] == assigned_location), None)
            available = current_stock.get("available") if current_stock and current_stock.get("available") is not None else -999

            if available >= 0:
                continue

            if method_type == "pickup" and pickup_location_id:
                match = next((lvl for lvl in inventory if lvl["location_id"] == pickup_location_id), None)
                pickup_available = match.get("available") if match and match.get("available") is not None else -999
                if pickup_available >= 0:
                    continue

            full = next((lvl for lvl in inventory if (lvl.get("available") or 0) >= quantity), None)
            if full:
                move_line_items(fo_id, full["location_id"], [{"id": item_id, "quantity": quantity}], assigned_location)
                continue

            qty_remaining = quantity
            for lvl in sorted(inventory, key=lambda x: -(x.get("available") or 0)):
                available = lvl.get("available") or 0
                if available <= 0:
                    continue

                pull_qty = min(qty_remaining, available)
                move_line_items(fo_id, lvl["location_id"], [{"id": item_id, "quantity": pull_qty}], assigned_location)
                qty_remaining -= pull_qty
                if qty_remaining == 0:
                    break

            if qty_remaining > 0 and assigned_location != int(PRIMARY_LOCATION_ID):
                move_line_items(
                    fo_id,
                    PRIMARY_LOCATION_ID,
                    [{"id": item_id, "quantity": qty_remaining}],
                    assigned_location,
                )

        if to_move:
            move_line_items(fo_id, PRIMARY_LOCATION_ID, to_move, assigned_location)

    mark_as_processed(order_id)

