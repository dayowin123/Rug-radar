# Rug Radar: 3-minute demo video script

**Setup before recording:** bot running with a Demo or Analyst key and a Gemini key. Watch-alert thresholds are temporarily low (`WATCH_LIQ_DROP_PCT=5`, `WATCH_INTERVAL_MIN=1`) so an alert can fire on camera. A brief channel exists with at least one scan cycle already in it. Prepare: one blue-chip mint (BONK `DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263`), one token from the last hour's `/new_pools` that scores Danger (pick it just before recording), and a wallet with a few memecoins.

Screen layout: Telegram desktop on the left, GeckoTerminal tab on the right.

---

### 0:00–0:15 · Hook
**On screen:** Telegram group spam full of "🚀 next 100x" token addresses.
**Voice:** "Thousands of tokens launch on Solana every day, and most of them are built to rug. Rug Radar is a Telegram agent that tells you how risky a token is in seconds, and every number it shows comes from real data."

### 0:15–0:55 · `/check` on a risky new token
**Action:** paste the risky token's address into the bot.
**Voice:** "I paste an address. Rug Radar pulls the token, its pools, holders and security flags from the Coingecko onchain API, then reads the mint account straight from Solana."
**Point at:** the 🔴 score, then the "Why this score" list.
"Score 7x out of 100, Danger. Here's exactly why. Mint authority is still live, read onchain. The top 10 wallets hold 8x%. The pool is 40 minutes old with 6K of liquidity. Each line shows the points it added. No black box."
**Point at:** the memo line.
"The memo is written by Gemini, but Gemini only sees these facts. Code checks every number in its answer against the data, and if one doesn't match, the memo is thrown away and replaced with a template."
**Click:** the "Pool chart" link to open GeckoTerminal and show the same liquidity.

### 0:55–1:15 · Contrast with a blue chip
**Action:** `/check` BONK.
**Voice:** "Same check on BONK. Authorities revoked, deep liquidity, a market that's months old. Safe, with one mild flag for holder concentration. The score moves with the data, not with hype."

### 1:15–1:45 · `/scanwallet` (the Solana part)
**Action:** `/scanwallet <wallet>`.
**Voice:** "Now a whole wallet. Rug Radar lists every SPL and Token-2022 account the wallet owns over Solana RPC, prices them with Coingecko, and scores the biggest positions. You can see how much of this wallet is in Danger tokens, and it flags the unpriced airdrop spam you should never touch."
**Mention:** "It also audits Token-2022 extensions like permanent delegates, transfer hooks and transfer taxes. Those are Solana-specific traps most scanners miss."

### 1:45–2:15 · Autonomous agent: scanner + daily brief
**Action:** show the logs, or `/status` (scanner heartbeat), then open the brief channel.
**Voice:** "Rug Radar also works when nobody's asking. Every 10 minutes it pulls new Solana pools from Coingecko, drops thin liquidity, honeypot patterns and wash trading, and deep-scores what survives. Once a day it posts the cleanest new tokens to this channel, with liquidity re-checked live so a token that rugged an hour ago never makes the list." Then `/brief`.

### 2:15–2:40 · `/watch` alert
**Action:** `/watch <risky token>`, then cut to the alert arriving (pre-recorded if needed): "🚨 Liquidity fell 6x%: $6.1K → $2.0K".
**Voice:** "Holding something risky anyway? Watch it. If liquidity or price collapses, you get pinged right away, with a link to the chart."

### 2:40–3:00 · Close
**On screen:** README sections "How Coingecko API is used" / "How Solana is used", then the test run (`pytest -q` → 53 passed).
**Voice:** "Coingecko onchain data for markets, holders and security. Solana RPC for live mint state, Token-2022 checks and wallets. Gemini for words, never for numbers. It's open source, tested, and you can deploy it in one click. Rug Radar: check before you ape."
**End card:** bot handle, repo URL, "Data provided by Coingecko API".

---

**Recording tips:** record at 1080p and trim the waits. Keep each command result on screen for 2–3 seconds. Blur any real wallet that isn't yours or isn't public.
