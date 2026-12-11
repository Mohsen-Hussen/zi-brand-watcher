#!/usr/bin/env python3
"""
ZiBrand auto-order.

Polls the store every 3 minutes (inside one GitHub Actions run). The moment
ALL target hoodies are available at the same time, it places ONE Cash-on-Delivery
order containing all of them, exactly once, then marks itself done and disables
the workflow.

Safety rules (the owner's most important requirement: never buy twice):
  * order_state.json is committed to the repo BEFORE the submit button is
    pressed (status "attempting"). A later run that sees "attempting",
    "ordered" or "manual" never tries to buy again.
  * If the result of the submit click is unclear, the status stays at
    "unconfirmed" and the bot never retries; it only alerts.
  * If checkout cannot be automated (captcha, missing field, mismatch in the
    cart), it stops BEFORE submitting and sends a Telegram alert with a ready
    cart link instead.
  * Personal details come from GitHub Actions secrets (ORDER_*), never from the
    repo, because the repo is public.

DRY_RUN=true walks through checkout with one currently available item and stops
before the final button. It never writes order_state.json and never submits.
"""
import json
import os
import re
import subprocess
import sys
import time

import check_stock as cs

ORDER_STATE = "order_state.json"
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "270"))   # one run ~ 4.5 minutes
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "180"))   # 1 check every 3 minutes
MAX_ITEM_PRICE = 795  # EGP per hoodie - never pay more than this per item
STORE = "https://www.zibrand.store"
FEED = STORE + "/collections/all/products.json?limit=250"

# (label, product title, colour, size) - matched against the live feed on every
# poll. The store re-creates products between drops, so variant ids are resolved
# from the feed instead of being hardcoded: a product that is not published yet
# (or a size that is gone) simply counts as not available and the bot keeps
# waiting.
TARGETS = [
    ("Bold - DARK GRAY / 2XL", "bold", "dark gray", "2XL"),
    ("BRUTALITY - BROWN / 2XL", "brutality", "brown", "2XL"),
    ("Valhalla - dark green / 2XL", "valhalla", "dark green", "2XL"),
    ("AFTER LIFE - burgundy / M", "after life", "burgundy", "M"),
    ("DISCIPLINE - BROWN / XL", "discipline", "brown", "XL"),
    ("identity - BURGUNDY / XL", "identity", "burgundy", "XL"),
]

DRY = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
TERMINAL = ("attempting", "ordered", "unconfirmed", "manual")


# ----------------------------------------------------------------- state ----
def load_ostate():
    try:
        with open(ORDER_STATE, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def save_ostate(state, message):
    """Write order_state.json and push it. Returns True only if the push worked."""
    if DRY:
        print("[dry-run] would save state:", state.get("status"))
        return True
    with open(ORDER_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "github-actions[bot]@users.noreply.github.com")
    git("add", ORDER_STATE)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return True  # nothing changed
    c = git("commit", "-m", message + " [skip ci]")
    if c.returncode != 0:
        print("[error] git commit failed:", c.stderr.strip()[:200])
        return False
    for _ in range(3):
        git("pull", "--rebase", "--autostash")
        p = git("push")
        if p.returncode == 0:
            return True
        print("[warn] git push failed:", p.stderr.strip()[:200])
        time.sleep(2)
    return False


# ------------------------------------------------------------------ feed ----
def fetch_feed():
    last = None
    for attempt in range(2):
        try:
            data = json.loads(cs.http_get(FEED))
            products = data.get("products") or []
            if not products:
                raise ValueError("feed returned no products")
            return products
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3)
    raise last


def variant_map(products):
    out = {}
    for p in products:
        for v in p.get("variants", []):
            out[v.get("id")] = (p.get("title"), v.get("title"), bool(v.get("available")))
    return out


def cart_link(ids):
    return STORE + "/cart/" + ",".join(f"{i}:1" for i in ids)


def norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def resolve_targets(products):
    """Match each TARGETS entry to a live variant in the feed.

    Returns [(label, variant_id, words)] with variant_id None when the product or
    size is not published yet. `words` are the lower-case strings the checkout
    summary must contain (product + colour; the size is already pinned by the
    resolved variant id).
    """
    out = []
    for label, title, colour, size in TARGETS:
        want_title, want_colour, want_size = norm(title), norm(colour), norm(size)
        vid = None
        for p in products:
            ptitle = norm(p.get("title"))
            if ptitle != want_title and not ptitle.startswith(want_title + " "):
                continue
            for v in p.get("variants", []):
                opts = [norm(o) for o in (v.get("option1"), v.get("option2"), v.get("option3")) if o]
                if want_colour in opts and want_size in opts:
                    vid = v.get("id")
                    break
            if vid:
                break
        out.append((label, vid, (want_title, want_colour)))
    return out


# ---------------------------------------------------------- playwright ------
def start_install():
    """Install Playwright + Chromium in the background while we poll."""
    if os.environ.get("PW_READY"):
        return subprocess.Popen("true", shell=True)
    cmd = (
        "python3 -m pip install --quiet playwright && "
        "python3 -m playwright install --with-deps chromium"
    )
    return subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        raise RuntimeError(f"missing secret {name}")
    return v


def first_visible(page, locators):
    for loc in locators:
        try:
            if loc.count() and loc.first.is_visible():
                return loc.first
        except Exception:  # noqa: BLE001
            continue
    return None


def fill_field(page, label, value, locs):
    el = first_visible(page, locs)
    if not el:
        raise RuntimeError(f"checkout field not found: {label}")
    el.click()
    el.fill(value)
    print(f"[checkout] filled {label}")


class HoldOrder(RuntimeError):
    """Price/terms mismatch: hold immediately, alert, never retry automatically."""



def run_checkout(ids, expected, submit):
    """
    Drive the Shopify checkout. Returns ("ready", info) when stopped before
    submit (dry run), or ("submitted", info) after pressing the final button.
    Raises RuntimeError for anything that should stop the purchase.
    """
    from playwright.sync_api import sync_playwright

    full_name = need("ORDER_FULL_NAME")
    parts = full_name.split(" ", 1)
    first, last = parts[0], (parts[1] if len(parts) > 1 else parts[0])
    email = need("ORDER_EMAIL") if submit else os.environ.get("ORDER_EMAIL", "")
    phone = need("ORDER_PHONE")
    phone2 = os.environ.get("ORDER_PHONE2", "").strip()
    address = need("ORDER_ADDRESS")
    city = need("ORDER_CITY")
    gov = need("ORDER_GOVERNORATE")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--disable-blink-features=AutomationControlled"]
        )
        ctx = browser.new_context(
            user_agent=cs.UA, locale="en-EG", viewport={"width": 1366, "height": 900}
        )
        page = ctx.new_page()
        page.set_default_timeout(25000)
        try:
            page.goto(cart_link(ids), wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            page.goto(STORE + "/checkout", wait_until="domcontentloaded")
            page.wait_for_url(re.compile(r"/checkouts?/"), timeout=30000)
            page.wait_for_selector("text=Delivery", timeout=30000)
            print("[checkout] reached checkout page")

            body = page.inner_text("body").lower()
            if "hcaptcha" in page.content().lower() and page.locator("iframe[src*='hcaptcha']").count():
                raise RuntimeError("captcha present at checkout")
            if "verify you are human" in body or "i'm not a robot" in body:
                raise RuntimeError("bot check at checkout")

            if email:
                fill_field(page, "email", email, [
                    page.get_by_label("Email", exact=True),
                    page.locator("input[name='email']"),
                    page.locator("input[autocomplete='email']"),
                ])
            else:
                print("[dry-run] email not filled on purpose")
            # make sure marketing / save-info boxes are off
            for lbl in ("Email me with news and offers", "Save this information for next time"):
                try:
                    cb = page.get_by_label(lbl)
                    if cb.count() and cb.first.is_checked():
                        cb.first.uncheck()
                except Exception:  # noqa: BLE001
                    pass
            fill_field(page, "first name", first, [page.get_by_label("First name"), page.locator("input[name='firstName']")])
            fill_field(page, "last name", last, [page.get_by_label("Last name"), page.locator("input[name='lastName']")])
            fill_field(page, "address", address, [page.get_by_label("Address", exact=True), page.locator("input[name='address1']")])
            if phone2:
                apt = first_visible(page, [page.get_by_label("Apartment, suite, etc. (optional)"), page.locator("input[name='address2']")])
                if apt:
                    apt.fill("Alt phone " + phone2)
            fill_field(page, "city", city, [page.get_by_label("City"), page.locator("input[name='city']")])
            sel = first_visible(page, [page.get_by_label("Governorate"), page.locator("select[name='zone']")])
            if not sel:
                raise RuntimeError("governorate field not found")
            try:
                sel.select_option(label=gov)
            except Exception:  # noqa: BLE001
                sel.select_option(label=re.sub(r"^\s+|\s+$", "", gov).title())
            print("[checkout] selected governorate")
            fill_field(page, "phone", phone, [page.get_by_label("Phone"), page.locator("input[name='phone']")])

            # shipping method appears after the address is complete
            page.wait_for_timeout(2500)
            page.wait_for_selector("text=Shipping method", timeout=20000)
            rates = page.locator("input[type='radio'][name*='shipping' i], input[type='radio'][id*='shipping' i]")
            page.wait_for_timeout(2500)
            n = rates.count()
            print(f"[checkout] shipping options visible: {n}")
            if n:
                if not any(rates.nth(i).is_checked() for i in range(n)):
                    rates.first.check(force=True)
                    page.wait_for_timeout(2000)
            else:
                print("[checkout] no radio found; assuming a rate is preselected")

            cod = first_visible(page, [page.get_by_label(re.compile("Cash on Delivery", re.I)), page.get_by_role("radio", name=re.compile("Cash on Delivery", re.I))])
            if cod:
                try:
                    cod.check(force=True)
                except Exception:  # noqa: BLE001
                    cod.click(force=True)
                page.wait_for_timeout(1500)
                print("[checkout] Cash on Delivery selected")
            else:
                body_txt = page.inner_text("body")
                if re.search(r"cash on delivery|\bcod\b", body_txt, re.I):
                    print("[checkout] Cash on Delivery shown as the only payment method (no radio); continuing")
                else:
                    pay_i = body_txt.lower().find("payment")
                    print("[diag] payment section:", " | ".join(body_txt[pay_i:pay_i + 300].split("\n"))[:300])
                    raise RuntimeError("Cash on Delivery option not found")

            summary = page.inner_text("body").lower()
            lines = [ln.strip() for ln in summary.split("\n") if ln.strip()]
            for label, vid, words in expected:
                if not all(w in summary for w in words):
                    raise HoldOrder(f"cart mismatch: {label} not in order summary")

            # price guard: every item must be at or below the approved E£795
            if not DRY:
                for label, vid, words in expected:
                    key = words[0]
                    price = None
                    for ln in lines:
                        if key in ln:
                            pm = re.search(r"e£\s*([\d,\.]+)", ln)
                            if pm:
                                price = float(pm.group(1).replace(",", ""))
                                break
                    if price is None:
                        raise HoldOrder(f"could not verify the displayed price for {label}; holding")
                    if price > MAX_ITEM_PRICE:
                        raise HoldOrder(
                            f"price for {label} is E£{price:.0f}, above the approved E£{MAX_ITEM_PRICE}; holding")
                    print(f"[checkout] price ok: {label} E£{price:.0f} <= {MAX_ITEM_PRICE}")

            m = re.search(r"total\s*egp\s*e£\s*([\d,\.]+)", summary.replace("\n", " "))
            if not m:
                raise HoldOrder("could not read the merchant's displayed total; holding")
            total = m.group(1)
            print(f"[checkout] order summary matches {len(expected)} items; COD total E£{total}")

            btn = page.get_by_role("button", name=re.compile(r"Complete order|Finalize order|Pay now", re.I))
            if not btn.count():
                raise RuntimeError("submit button not found")
            if not submit:
                print("[dry-run] stopping before the final button; enabled =", btn.first.is_enabled())
                return "ready", {"total": total}

            if not btn.first.is_enabled():
                raise RuntimeError("submit button disabled")

            # --- point of no return: record the attempt first -------------
            st = load_ostate()
            st.update({"status": "attempting", "attempt_at": int(time.time()), "total": total})
            if not save_ostate(st, "order: attempting"):
                raise RuntimeError("could not record attempt in repo; not submitting")
            btn.first.click()
            try:
                page.wait_for_url(re.compile(r"thank|/orders/|confirmation", re.I), timeout=60000)
            except Exception:  # noqa: BLE001
                pass
            after = page.inner_text("body")
            ok = bool(re.search(r"thank you|order is confirmed|order confirmed", after, re.I)) or bool(
                re.search(r"thank|/orders/|confirmation", page.url, re.I))
            num = re.search(r"#\s?([A-Z]*\d{3,})", after)
            return ("ordered" if ok else "unconfirmed"), {"total": total, "number": num.group(1) if num else ""}
        finally:
            browser.close()


# ----------------------------------------------------------------- main -----
def disable_workflow():
    r = subprocess.run(
        ["gh", "workflow", "disable", "stock-check.yml"],
        capture_output=True, text=True,
        env={**os.environ, "GH_TOKEN": os.environ.get("GH_TOKEN", "")},
    )
    print("[workflow] disable:", r.returncode, (r.stdout + r.stderr).strip()[:200])
    return r.returncode == 0


def handle_all_available(ids, install, expected):
    st = load_ostate()
    if install is not None:
        try:
            install.wait(timeout=240)
        except Exception:  # noqa: BLE001
            pass
    try:
        result, info = run_checkout(ids, expected, submit=True)
    except HoldOrder as e:
        st = load_ostate()
        st["status"] = "manual"
        st["note"] = str(e)[:200]
        save_ostate(st, "order: held (price/terms guard)")
        cs.send_telegram(
            "ZiBrand auto-order HELD: " + str(e)[:150] +
            ". The bot will NOT buy. Check the store and order manually if you still want it.\n" + cart_link(ids))
        return "stop"
    except Exception as e:  # noqa: BLE001
        st = load_ostate()
        if st.get("status") in TERMINAL:  # failed after recording the attempt
            st.update({"status": "unconfirmed", "note": str(e)[:200]})
            save_ostate(st, "order: unconfirmed")
            cs.send_telegram(
                "ZiBrand auto-order: the order may or may not have gone through "
                f"({str(e)[:120]}). The bot will NOT retry. Check your email / the store "
                "and order manually if needed.\n" + cart_link(ids))
            return "stop"
        st["prepare_failures"] = int(st.get("prepare_failures", 0)) + 1
        print(f"[error] checkout failed before submit ({st['prepare_failures']}): {e}")
        if st["prepare_failures"] == 1:
            # Owner's rule (Dec 4): alert on the FIRST failed attempt, then keep retrying
            # on later runs. Nothing is marked terminal here, so the bot tries again.
            cs.send_telegram(
                "ZiBrand: ALL 6 hoodies are available but the auto-order could not complete "
                f"checkout ({str(e)[:120]}). The bot keeps retrying on the next runs. Order "
                "manually only if you want it now - if you do, tell Instinct to switch the bot "
                "off so it cannot buy twice:\n" + cart_link(ids))
        save_ostate(st, "order: prepare failure")
        return "retry"
    st = load_ostate()
    st.update({"status": result, **info, "done_at": int(time.time())})
    save_ostate(st, f"order: {result}")
    if result == "ordered":
        cs.send_telegram(
            "ZiBrand: order placed for all 6 hoodies (Cash on Delivery). "
            f"Total E£{info.get('total','?')}. Order {info.get('number','')} - check your email. "
            "The watcher is now turned off.")
        disable_workflow()
    else:
        cs.send_telegram(
            "ZiBrand: the order was submitted but I could not confirm it. The bot will NOT "
            "retry. Check your email and the store before ordering again.")
    return "stop"


def main():
    st = load_ostate()
    if not DRY and st.get("status") in TERMINAL:
        print("order_state:", st.get("status"), "- nothing to do")
        return 0

    install = start_install()

    if DRY:
        products = fetch_feed()
        pick = next(((v["id"], p["title"], v["title"]) for p in products for v in p.get("variants", []) if v.get("available") and "pant" not in p["title"].lower()), None)
        if not pick:
            print("[dry-run] nothing in stock to test with")
            return 0
        vid, ptitle, vtitle = pick
        words = tuple(w.lower() for w in (ptitle,))
        print(f"[dry-run] testing with an in-stock item (variant {vid})")
        install.wait(timeout=300)
        res, info = run_checkout([vid], [("test", vid, words)], submit=False)
        print("[dry-run] result:", res, info)
        return 0

    deadline = time.time() + LOOP_SECONDS
    while True:
        try:
            products = fetch_feed()
        except Exception as e:  # noqa: BLE001
            print(f"[warn] feed failed: {e}")
            if not st.get("slow"):
                st["slow"] = True
                save_ostate(st, "order: slow mode (5 min checks)")
            return 0  # next run (5 min later) does a single check first
        if st.get("slow"):
            st["slow"] = False
            save_ostate(st, "order: back to 3 min checks")
        vm = variant_map(products)
        resolved = resolve_targets(products)
        ids = [r[1] for r in resolved if r[1]]
        missing = [r[0] for r in resolved if not r[1]]
        avail = [bool(vm.get(r[1], (None, None, False))[2]) if r[1] else False for r in resolved]
        print("targets available:", sum(avail), "of", len(resolved))
        if missing:
            print("[wait] not in the feed yet:", ", ".join(missing))
        if all(avail):
            r = handle_all_available(ids, install, resolved)
            if r == "stop":
                return 0
        if time.time() + POLL_SECONDS > deadline:
            return 0
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
