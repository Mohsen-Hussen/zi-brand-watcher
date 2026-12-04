# ZiBrand hoodie stock watcher

Watches the [ZiBrand hoodies collection](https://www.zibrand.store/collections/hoodies)
and sends you a **Telegram message the moment a hoodie opens for order** (when it
stops being "coming soon"). Runs for free in the cloud via GitHub Actions — your
PC can be off.

> Originally planned for WhatsApp, but the free CallMeBot relay closed new
> signups, so this uses Telegram instead — free, instant, and far more reliable.

## How it works

The store runs on Shopify, which exposes a public feed at
`.../collections/hoodies/products.json`. Every size/color variant has an
`"available"` flag that is currently `false` for all hoodies (that's the "coming
soon" state). The watcher polls that feed every ~5 minutes and messages you the
instant any variant flips to `true`. A small `state.json` remembers what was
already open, so you're pinged only on the change — not every run.

> Alerts still go to Telegram as before. On top of that, `auto_order.py` can place
> one Cash-on-Delivery order automatically (see "Auto-order" below).

## Auto-order

`auto_order.py` runs inside each workflow run. It checks the store every 3
minutes for ~4.5 minutes per run. When **all 6 target hoodies are available at the
same time** it places **one** combined Cash-on-Delivery order, then turns the
workflow off.

- Targets are listed in `TARGETS` at the top of `auto_order.py` (product, colour, size).
  Current targets (6, one combined order, max E£795 per item): Bold dark gray 3XL,
  BRUTALITY brown 3XL, Valhalla dark green 3XL, AFTER LIFE burgundy L, DISCIPLINE
  brown 2XL, identity burgundy 2XL. If any item shows a price above E£795, the bot
  holds and does not buy.
- **Buys only once.** `order_state.json` is committed *before* the final button is
  pressed. If its status is `attempting`, `ordered`, `unconfirmed` or `manual`, the
  bot never tries again. After a confirmed order the workflow disables itself.
- Telegram notifications: all targets available, order placed (watcher turned off),
  price-over-cap hold, and checkout failures.
- If a check fails (for example the store rate-limits it), the run stops early and
  the next run, 5 minutes later, tries again.
- If checkout cannot be automated safely (captcha, missing field, cart mismatch) it
  stops before submitting and sends a Telegram alert with a cart link for all 6 on the
  first failed attempt, then keeps retrying on the following runs. If you order manually
  after that alert, switch the bot off first or it may place a second order.
- Delivery details come from repository secrets (the repo is public, so they are
  never in the code): `ORDER_FULL_NAME`, `ORDER_EMAIL`, `ORDER_PHONE`, `ORDER_PHONE2`,
  `ORDER_ADDRESS`, `ORDER_CITY`, `ORDER_GOVERNORATE`.
- Test without buying: Actions > "Run workflow" > tick **dry_run**. It walks through
  checkout with one in-stock item and stops before the final button.
- To stop it manually: disable the workflow in the Actions tab, or delete the
  cron-job.org job.

---

## Setup (one-time, ~10 minutes)

### 1. Create a Telegram bot and get your chat ID (you must do this)

1. In Telegram, open a chat with **@BotFather**, send `/newbot`, and follow the
   prompts. It gives you a **bot token** like `123456789:AAE...xyz`. Keep it.
2. Open a chat with **your new bot** and send it any message (e.g. `hi`). This is
   required — a bot can't message you until you've messaged it first.
3. Get your **chat ID**: open a chat with **@userinfobot** and it replies with
   your numeric ID (e.g. `5566778899`). That's your `TELEGRAM_CHAT_ID`.
   - Alternative: after step 2, visit
     `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser and read
     the `"chat":{"id": ...}` value.

Docs: https://core.telegram.org/bots#how-do-i-create-a-bot

### 2. Put the code on GitHub

Create a new repository (can be private) and push this folder to it. With the
GitHub CLI:

```powershell
gh repo create zi-brand-watcher --private --source . --remote origin --push
```

Or create the repo on github.com and follow its "push an existing repository"
instructions.

### 3. Add your Telegram secrets to the repo

In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**.
Add two secrets:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the bot token from @BotFather (e.g. `123456789:AAE...xyz`) |
| `TELEGRAM_CHAT_ID` | your numeric chat ID (e.g. `5566778899`) |

*(Optional)* To watch only specific hoodies instead of all of them, add a
repository **variable** (not secret) named `WATCH_PRODUCTS`, e.g. `DNA,BRUTALITY`.

### 4. Turn it on

Open the repo's **Actions** tab, enable workflows if prompted, pick
**ZiBrand stock watcher**, and click **Run workflow** once to test. Check the run
log: it prints how many products it saw. Since everything is "coming soon" now,
you won't get a message yet; you will the moment a hoodie opens.

The workflow also has its own built-in schedule (every 5 minutes), so it works
right after this step. GitHub runs scheduled jobs on a best-effort basis though,
and gaps of several hours can happen. For a reliable 5-minute check, do step 5.

### 5. (Recommended) A reliable 5-minute trigger with cron-job.org

cron-job.org is a free service that calls GitHub every 5 minutes on time and
starts the workflow for you. You do this once, and only if you want exact timing.

1. Create a GitHub token for it: **GitHub > Settings > Developer settings >
   Personal access tokens > Fine-grained tokens > Generate new token**.
   - Repository access: **Only select repositories**, pick this repo.
   - Permissions: **Actions: Read and write**. Nothing else.
   - Keep the token private. Never commit it to the repo.
2. Sign up at https://cron-job.org and click **Create cronjob**.
   - **URL:** `https://api.github.com/repos/<YOUR_USER>/zi-brand-watcher/actions/workflows/stock-check.yml/dispatches`
   - **Schedule:** every 5 minutes.
3. Open the **Advanced** tab:
   - **Request method:** `POST`
   - **Headers:** `Authorization: Bearer <YOUR_TOKEN>`, `Accept: application/vnd.github+json`, `Content-Type: application/json`
   - **Request body:** `{"ref":"main"}`
4. Click **Test run**. GitHub answers with status 204 and a new run shows up in
   the **Actions** tab. Then **Save**.

If you skip this step the built-in GitHub schedule still runs, just less
punctually.

---

## Test the alert works

After you've added the `TELEGRAM_BOT_TOKEN` secret:

1. Go to the repo's **Actions** tab → **ZiBrand stock watcher** → **Run workflow**.
2. **Tick the "Send a test Telegram message" box**, then run it.
3. You should get a Telegram message within a few seconds confirming it's wired up.

A normal (unticked) run instead checks stock and logs `Checked N products` —
the real alert fires automatically the moment a hoodie opens for order.

## Run locally (optional)

Requires Python 3 (the cloud runner already has it; Windows may not).

```powershell
$env:TELEGRAM_BOT_TOKEN="123456789:AAE...xyz"; $env:TELEGRAM_CHAT_ID="5566778899"; python3 check_stock.py
```

To confirm Telegram delivery works end-to-end, temporarily put a real variant ID
in `state.json`'s `available` list, run once (you'll get a "newly available"
ping for everything *not* in that list — or just trust the first real run). The
simplest check: a manual workflow run that logs `Checked N products` with no
`[error]` lines means the pipeline is healthy.

## Tuning

- **Frequency:** change the interval in your cron-job.org job, or edit the `cron`
  in `.github/workflows/stock-check.yml` (`*/5 * * * *` = every 5 min, GitHub's
  minimum for scheduled jobs).
- **Which hoodies:** set the `WATCH_PRODUCTS` repo variable.

## Want WhatsApp instead of Telegram?

Swap the `send_telegram()` function in `check_stock.py` for a WhatsApp provider:
- **CallMeBot** (free) — re-opens signups periodically; was full at build time.
- **TextMeBot** (low cost) — same simple HTTP API as CallMeBot.
- **Twilio WhatsApp** (official) — most robust, needs a Twilio account.
