#!/usr/bin/env python3
"""
ZiBrand hoodie stock watcher.

Polls the Shopify collection feed and sends a Telegram message the moment any
watched hoodie variant flips from "coming soon" (available=false) to
available=true.

The store sits behind Cloudflare, which now answers plain HTTP/1.1 requests to
the collection/product paths with 429 "local_rate_limited" (Python's urllib can
only speak HTTP/1.1, so it gets blocked). Requests are therefore made over
HTTP/2 with curl. If the check cannot read the store it sends a Telegram alert
instead of crashing, and a later good check reports that it recovered.

State is persisted in state.json so you are only pinged on the *transition*,
not on every run. Standard library only - no pip installs needed.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# --- Configuration (all overridable via environment variables) ---------------
COLLECTION_URL = os.environ.get(
    "COLLECTION_URL",
    "https://www.zibrand.store/collections/hoodies/products.json?limit=250",
)
STORE_LINK = os.environ.get(
    "STORE_LINK", "https://www.zibrand.store/collections/hoodies"
)
STATE_FILE = os.environ.get("STATE_FILE", "state.json")

# Optional: comma-separated substrings. Only product titles containing one of
# these (case-insensitive) are watched. Empty = watch every hoodie.
# e.g. WATCH_PRODUCTS="DNA,BRUTALITY"
WATCH = [w.strip().lower() for w in os.environ.get("WATCH_PRODUCTS", "").split(",") if w.strip()]

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

MAX_LINES = 30             # cap message length if the whole store opens at once
ATTEMPTS = 3               # tries per check before giving up
RETRY_DELAY = 5            # seconds between those tries
ALERT_COOLDOWN = 3 * 3600  # don't repeat the same failure alert more often than this

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def curl_get(url):
    """GET a URL over HTTP/2 using curl, which the store's CDN accepts."""
    cmd = [
        "curl", "-sS", "--fail", "--http2", "--compressed",
        "--retry", "2", "--retry-delay", "3", "--retry-all-errors",
        "-m", "30",
        "-A", UA,
        "-H", "Accept: application/json, text/html;q=0.9, */*;q=0.8",
        "-H", "Accept-Language: en-US,en;q=0.9",
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"curl exited {proc.returncode}: {(proc.stderr or '').strip()[:300]}"
        )
    return proc.stdout


def urllib_get(url):
    """Fallback if curl is unavailable. HTTP/1.1 only, so the store may 429."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def http_get(url):
    try:
        return curl_get(url)
    except FileNotFoundError:
        print("[warn] curl not found - falling back to urllib (may be rate limited)")
        return urllib_get(url)


def fetch_products():
    last = None
    for attempt in range(ATTEMPTS):
        try:
            data = json.loads(http_get(COLLECTION_URL))
            products = data.get("products") or []
            if not products:
                raise ValueError("feed returned no products")
            return products
        except Exception as e:  # noqa: BLE001 - retry on anything network-shaped
            last = e
            print(f"[warn] attempt {attempt + 1}/{ATTEMPTS} failed: {e}")
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_DELAY)
    raise last


def is_watched(product):
    if not WATCH:
        return True
    title = (product.get("title") or "").lower()
    return any(w in title for w in WATCH)


def current_available(products):
    """Return {variant_id: human_label} for every available watched variant."""
    avail = {}
    for p in products:
        if not is_watched(p):
            continue
        for v in p.get("variants", []):
            if v.get("available"):
                key = str(v.get("id"))
                avail[key] = (
                    f"{p.get('title')} — {v.get('title')} ({v.get('price')} EGP)"
                )
    return avail


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
            return state if isinstance(state, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(available_keys, failing=None, last_alert_at=None):
    # Note: last_checked is a DATE (not a timestamp) on purpose. state.json then
    # only changes once per day (or when availability changes), so GitHub commits
    # it ~once a day. That daily commit keeps the repo "active" so GitHub never
    # auto-disables the scheduled workflow (which happens after 60 days idle),
    # while avoiding a commit on every single run.
    state = {
        "available": sorted(available_keys),
        "last_checked": time.strftime("%Y-%m-%d", time.gmtime()),
    }
    if failing is not None:
        state["failing"] = bool(failing)
    if last_alert_at:
        state["last_alert_at"] = int(last_alert_at)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def send_telegram(text):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[warn] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set — skipping send.")
        print("[message that would have been sent]\n" + text)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    ).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "ignore")[:200]
            print("[telegram]", resp.status, body)
    except Exception as e:  # noqa: BLE001 - never let a send error crash the run
        print("[error] Telegram send failed:", e)


def build_message(newly):
    lines = ["ZiBrand hoodies just opened for order!", ""]
    shown = sorted(newly)
    for lbl in shown[:MAX_LINES]:
        lines.append("- " + lbl)
    if len(shown) > MAX_LINES:
        lines.append(f"...and {len(shown) - MAX_LINES} more")
    lines += ["", "Order now: " + STORE_LINK]
    return "\n".join(lines)


def report_failure(err):
    """Tell the user the watcher is broken, at most once per cooldown window."""
    state = load_state()
    now = int(time.time())
    last = int(state.get("last_alert_at") or 0)
    print(f"[error] stock check failed: {err}")
    if now - last < ALERT_COOLDOWN:
        print(f"[info] failure alert already sent {now - last}s ago - staying quiet")
        save_state(state.get("available", []), failing=True, last_alert_at=last)
        return
    send_telegram(
        "ZiBrand watcher: the stock check is failing.\n\n"
        f"Reason: {err}\n\n"
        "The watcher keeps retrying on the next schedule, but you will not get a "
        "restock alert until this is fixed.\n" + STORE_LINK
    )
    save_state(state.get("available", []), failing=True, last_alert_at=now)


def main():
    # Manual test: lets you confirm Telegram delivery works without waiting for a
    # real drop. Triggered from the Actions "Run workflow" test checkbox.
    if os.environ.get("TEST_SEND", "").lower() in ("1", "true", "yes"):
        send_telegram(
            "Test alert: your ZiBrand hoodie watcher is wired up correctly. "
            "You'll get a message here the moment a hoodie opens for order."
        )
        return 0

    try:
        products = fetch_products()
    except Exception as e:  # noqa: BLE001 - report, never crash silently
        report_failure(e)
        return 0

    state = load_state()
    current = current_available(products)
    prev_keys = set(state.get("available", []))
    newly = [current[k] for k in current if k not in prev_keys]

    print(
        f"Checked {len(products)} products. "
        f"Available variants now: {len(current)}. Newly available: {len(newly)}."
    )

    if newly:
        send_telegram(build_message(newly))

    if state.get("failing"):
        send_telegram("ZiBrand watcher is working again - the stock check recovered.")

    save_state(set(current.keys()), failing=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
