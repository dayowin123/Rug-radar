# 🛰 Rug Radar

**A Telegram AI agent that screens Solana tokens for rug-pull risk, using Coingecko onchain data and live Solana state.**

Paste a token address and Rug Radar returns a **0–100 risk score** (🟢 Safe / 🟡 Caution / 🔴 Danger). It lists **every rule that fired, with the number behind it**, and adds a short plain-English memo written by Gemini. The memo may only use numbers from the data. Rug Radar also runs on its own: it scans new Solana pools around the clock, drops the obvious scams, posts a daily brief of the cleanest new tokens, and alerts you when a token you watch loses its liquidity.

> Built for the Coingecko × Superteam **Long Tail: AI Agents** track (build window 1–15 Dec 2026). The whole project was built inside that window.

**▶ Demo video (2:16):** https://youtu.be/8u2FoUH-lPU
**🤖 Try the bot:** https://t.me/rug_90radarbot · **📰 Daily brief channel:** https://t.me/rugRadardaily12 · Live on Render (free tier, first reply after idle can take ~50 s).

| `/check` | `/scanwallet` | `/brief` | `/watch` |
|---|---|---|---|
| ![check](docs/screenshots/check.png) | ![scanwallet](docs/screenshots/scanwallet.jpg) | ![brief](docs/screenshots/brief.jpg) | ![watch](docs/screenshots/watch.jpg) |

<!-- Add 2–4 screenshots/GIFs here before submitting, e.g.:
![/check result](docs/screenshots/check.png)
![wallet scan](docs/screenshots/scanwallet.png)
![daily brief](docs/screenshots/brief.png)
![watch alert](docs/screenshots/alert.png)
-->

---

## What it does

| Command | What happens |
|---|---|
| `/check <mint>` (or just paste an address) | Pulls market, pool, holder and security data from Coingecko, reads the mint account on Solana, scores the token, and writes a memo with links to the sources |
| `/scanwallet <wallet>` | Reads every SPL and Token-2022 balance in the wallet from Solana RPC, prices them with Coingecko, scores the largest positions, and flags unpriced airdrop spam |
| `/watch <mint>` · `/unwatch` · `/watches` | Saves a baseline, checks it every few minutes, and alerts you when liquidity or price drops past your thresholds |
| `/brief` | The cleanest new tokens the autonomous scanner found in the last 24h, with liquidity re-checked live |
| `/status` | Coingecko plan, API calls used, scanner heartbeat |

**Autonomous loop (no user needed)**, run by python-telegram-bot's JobQueue:
1. Every `SCAN_INTERVAL_MIN` it pulls the latest Solana pools.
2. A cheap prefilter drops thin liquidity, zero-sell honeypot patterns, pools already crashing, and wash-trading volume.
3. The survivors get the full `/check` pipeline. Anything that scores Danger is rejected.
4. Every result is stored in SQLite.
5. Once a day at `BRIEF_HOUR_UTC` it posts the lowest-risk survivors to `BRIEF_CHAT_ID`, with the reasons for each. Liquidity is re-verified first, so a token that rugged since the scan never makes the brief.

---

## How Coingecko API is used

Coingecko onchain data is the core of every answer. Rug Radar calls the Coingecko onchain (GeckoTerminal) REST API on network `solana`:

| Endpoint | Used for | Plan |
|---|---|---|
| `/onchain/networks/solana/tokens/{address}?include=top_pools` | price, FDV, market cap, total liquidity, 24h volume, top pools (age, buys/sells, price change) | Demo ✅ |
| `/onchain/networks/solana/tokens/{address}/info` | **GT Score**, holder count, **top-10 holder distribution**, **mint/freeze authority**, honeypot flag, developer holding % | Demo ✅ |
| `/onchain/networks/solana/pools/{pool}/ohlcv/hour` | 24h drawdown from high (catches crashes the 24h % hides) | Demo ✅ |
| `/onchain/networks/solana/new_pools?include=base_token,dex` | autonomous new-pool scanner | Demo ✅ |
| `/onchain/networks/solana/tokens/multi/{addresses}` | batch pricing for wallet scans, watch checks, brief re-checks (30 per call on Demo, 50 on paid plans) | Demo ✅ |
| `/onchain/networks/solana/tokens/{address}/top_holders` | largest-holder %, exact top-10 | 💼 Analyst+ (used only when `COINGECKO_PLAN=pro`) |

* **Both key types are supported:** `COINGECKO_PLAN=demo` uses `api.coingecko.com` with the `x-cg-demo-api-key` header. `COINGECKO_PLAN=pro` uses `pro-api.coingecko.com` with the `x-cg-pro-api-key` header, for Analyst, Lite or Pro keys.
* **Graceful degradation:** a paid-only endpoint is never called on Demo. If one returns 401/403 it is remembered and skipped. The data gap is shown to the user, and the next-best source fills in: holder distribution from `/info`, or the largest accounts read from Solana.
* **No key at all?** The bot falls back to the keyless public GeckoTerminal API, which has the same JSON shapes but a very low rate limit, so a judge can still try it.
* Built-in throttling for each plan, plus exponential backoff on 429.
* **Attribution:** every message that shows Coingecko data ends with *"Data provided by Coingecko API · onchain data via GeckoTerminal"*, linked as the [attribution guide](https://brand.coingecko.com/resources/attribution-guide) asks. Each `/check` also links the GeckoTerminal pool, the GeckoTerminal token page and the Coingecko coin page when there is one.

## How Solana is used

Rug Radar reads the Solana chain directly over JSON-RPC (`SOLANA_RPC_URL`). It does not depend on an indexer for the facts that matter most:

* **`getAccountInfo` on the mint (jsonParsed):** live **mint authority** and **freeze authority**, read straight from chain. When the chain answer and the indexed answer differ, the chain answer wins. Many brand-new tokens have no authority data in any index yet, so this check often decides the score.
* **Token-2022 extension audit:** flags a **permanent delegate** (can seize holders' tokens), a **transfer hook** (custom code on every transfer, which can block sells), a **transfer fee / tax**, and **default-frozen accounts**. These are Solana-specific rug vectors that generic scanners miss.
* **`getTokenAccountsByOwner`** for both the SPL Token and Token-2022 programs: powers `/scanwallet`, which turns any wallet into a risk report of its holdings.
* **`getTokenSupply` + `getTokenLargestAccounts`:** onchain top-10 concentration when Coingecko has no holder data yet.
* **`getBalance`:** SOL balance shown in wallet scans.

## Grounded AI memo (no invented numbers)

1. The scorer builds a facts JSON. Every value in it came from Coingecko or Solana, and each one records its source (`facts["sources"]`).
2. Gemini (`google-genai`, model set by `GEMINI_MODEL`) gets **only** that JSON, with instructions to use only the numbers in it.
3. A validator pulls every number out of the reply. It handles `$1.42M`, `40.6%`, `0.0000021` and similar formats, and ignores addresses and URLs. Each number must round-match a number in the facts. **If even one doesn't, or the call fails, the memo falls back to a deterministic template.** The message says which kind of memo you got.

## Risk score (transparent rules)

Higher means riskier. The total is capped at 100. Safe is 0–29, Caution 30–59, Danger 60+.

| Signal | Points |
|---|---|
| Honeypot flag (Coingecko) | +40, and the score is forced to at least 60 |
| Mint authority live | +25 |
| Token-2022 permanent delegate | +25 |
| Freeze authority live / accounts frozen by default | +15 / +15 |
| Liquidity < $1K / < $10K / < $50K | +25 / +18 / +8 |
| Oldest pool < 1h / < 24h / < 7d | +20 / +12 / +4 |
| Top-10 holders > 80% / > 50% / > 30% | +20 / +12 / +5 |
| Largest holder > 30% / > 15% (Analyst plan) | +10 / +5 |
| Developer wallet > 20% / > 5% | +10 / +5 |
| 24h volume / liquidity > 50× / > 10× | +10 / +5 |
| Price −80% in 24h / −50% in 24h / −70% from 24h high / −30% in 1h | +15 / +10 / +12 / +8 (worst one only) |
| ≥ 20 trades with zero sells / sells ≥ 70% of trades | +15 / +8 |
| Token-2022 transfer hook / transfer fee > 5% (any fee) | +10 / +10 (+4) |
| GeckoTerminal score < 30 | +5 |
| Each key check that couldn't be verified (mint, freeze, liquidity, holders) | +3 |

A missing value is never treated as "safe". The scorer lives in `rugradar/scorer.py` and is covered by unit tests.

## Architecture

```
Telegram ──► bot.py (handlers, JobQueue: scan / watches / daily brief)
                │
                ▼
             agent.py (Radar: check, scan_once, build_brief, check_watches, scan_wallet)
         ┌──────┼───────────────┬──────────────┐
   coingecko.py  solana_rpc.py   scorer.py      memo.py (Gemini + number validator)
   (demo/pro/    (mint state,    (rules)        db.py (aiosqlite: watches, scanned pools)
    public)       wallets)       facts.py (merges + cites every source)
```

## Setup

Requirements: Python 3.11+, a Telegram bot token from [@BotFather](https://t.me/BotFather), and a Coingecko API key (a free Demo key works). The Gemini key is optional.

```bash
git clone <your-repo-url> rug-radar && cd rug-radar
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in TELEGRAM_BOT_TOKEN, COINGECKO_API_KEY, COINGECKO_PLAN, GEMINI_API_KEY
python -m rugradar          # starts the bot (long polling) and the autonomous jobs
```

Then message your bot `/start`, and try `/check DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263` (BONK).

**Daily brief to a channel:** create a channel, add the bot as an admin, and set `BRIEF_CHAT_ID` (for example `-100…` or `@yourchannel`). Use `/brief` to preview it at any time.

### Try it without Telegram (CLI)

```bash
python -m rugradar.cli check <token_mint>            # human-readable report
python -m rugradar.cli check <token_mint> --json     # full facts + score + memo JSON
python -m rugradar.cli wallet <wallet_address>
python -m rugradar.cli scan                          # one autonomous scan cycle + the brief
```

### Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

The tests run offline against real Coingecko responses saved in `tests/fixtures/`. They cover every scoring rule, the parsers, the Token-2022 extension parser, the memo number validator (it rejects invented figures), plan and header selection, and a full scan → score → store → brief cycle with a mocked API.

### Deploy (Railway / Render)

* **Railway:** create a new project from the repo. Railway detects the `Dockerfile`. Add the variables from `.env.example`, and attach a volume at `/data` so watches persist.
* **Render:** `render.yaml` defines a Docker **background worker** with a disk at `/data`. Render workers are a paid instance type.
* **Any VPS:** `docker build -t rug-radar . && docker run --env-file .env -v $PWD/data:/data rug-radar`.

The `Procfile` (`worker: python -m rugradar`) also works on Heroku-style hosts.

## Security

* No secrets in the repo. `.env` is git-ignored and `.env.example` has placeholders only.
* The bot is read-only. It never asks for a seed phrase or private key, never signs anything, and never moves funds.

## Limits and honest caveats

* This is a screening tool, not financial advice. Clean data does not mean a token is safe.
* New-pool coverage per cycle depends on your plan's rate limit: 20 pools per page, set with `SCAN_PAGES`.
* The public Solana RPC rate-limits `getTokenLargestAccounts`. Use a free Helius or QuickNode URL in production.
* Holder data in Coingecko's `/info` endpoint is in beta. Rug Radar labels where each concentration number came from.

## Attribution

Data provided by [Coingecko API](https://www.coingecko.com/en/api?utm_source=rugradar&utm_medium=referral). Onchain data via [GeckoTerminal](https://www.geckoterminal.com?utm_source=rugradar&utm_medium=referral). Chain state via Solana JSON-RPC. Rug Radar is an independent project and is not endorsed by Coingecko.

MIT License.
