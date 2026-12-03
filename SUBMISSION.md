# Submission draft: Rug Radar (Long Tail: AI Agents)

> Fill in the bracketed fields before you submit on Superteam Earn. Deadline: **15 Dec 2026, 23:59 UTC**.

**Project name:** Rug Radar

**One-liner:** A Telegram agent that screens Solana tokens for rug risk. It explains each score from Coingecko onchain data and live Solana state, and it never invents a number.

**Links**
- Repo (public): [https://github.com/<you>/rug-radar]
- Live bot: [https://t.me/<your_bot_username>]
- Daily brief channel: [https://t.me/<your_channel>]
- Demo video (≤ 3 min): [YouTube / Loom / X link]

**Problem**
Most new Solana tokens are launched to be dumped. Retail traders find them in Telegram groups and have seconds to decide. The risk data exists: liquidity, holder concentration, mint/freeze authority, Token-2022 tricks, sell pressure. But it is spread across five tabs, and most "AI" bots answer with made-up confidence.

**What Rug Radar does**
- `/check <mint>` returns a 0–100 risk score with every rule and number that produced it, a Gemini memo that can only cite numbers from the data (checked by code, with a template fallback), and links to the GeckoTerminal and Coingecko source pages.
- Autonomous loop: every 10 minutes it scans new Solana pools, filters out obvious scams, and deep-scores the survivors. Once a day it posts a brief of the cleanest new tokens to a channel, with liquidity re-verified live.
- `/watch` sends an alert when a watched token's liquidity or price collapses.
- `/scanwallet <wallet>` reads all SPL and Token-2022 holdings from Solana RPC, then prices and scores each position.

**How Coingecko API is used**
Token Data (with top pools), Token Info (GT Score, holder distribution, mint/freeze authority, honeypot flag, developer holdings), pool OHLCV, new pools, multi-token batch pricing, and top holders on the Analyst plan. Demo and Pro keys are both supported (different base URLs and headers). Paid-only endpoints degrade gracefully. Coingecko attribution appears on every data message.

**How Solana is used**
Live mint and freeze authority come from `getAccountInfo` on the mint. A Token-2022 extension audit flags permanent delegates, transfer hooks, transfer fees and default-frozen accounts. Wallet holdings come from `getTokenAccountsByOwner` (both token programs). When no indexer has holder data yet, onchain concentration comes from `getTokenLargestAccounts` and `getTokenSupply`.

**Why it fits the track's lens ("acts reliably on its own, answers grounded in data")**
- It runs unattended on JobQueue: it scans, filters, scores, stores, re-verifies and posts.
- Every figure traces to a source recorded in `facts["sources"]`. The LLM output is validated number by number, and an ungrounded memo is replaced instead of shown.
- The scoring is deterministic and unit-tested (53 offline tests on real Coingecko fixtures).

**Built during the hackathon:** yes, this is a new project. All code was written from 1 Dec 2026 onward.

**Tech:** Python 3.11, python-telegram-bot v21 (async + JobQueue), httpx, aiosqlite, google-genai (Gemini), Solana JSON-RPC. Deploys with Docker (Railway or Render).

**Team:** [Your name / handle] · X: [@handle] · Telegram: [@handle]

**Screenshots (2–4):** [check.png] [scanwallet.png] [brief.png] [alert.png]. Put them in `docs/screenshots/` and link them in the README.

**Build in public:** [link to your X posts tagging @coingecko_api and @superteam]
