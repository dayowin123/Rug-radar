"""Rug Radar core: the agent's skills, independent of Telegram.

check()        one token -> facts -> score -> memo
scan_once()    autonomous loop step: new Solana pools -> prefilter -> deep-score survivors -> store
build_brief()  cleanest new tokens of the last 24h, re-verified live
check_watches() liquidity / price drop alerts for watched tokens
scan_wallet()  Solana wallet -> SPL holdings (RPC) -> priced + scored with Coingecko data
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .coingecko import CoingeckoClient, CoingeckoError
from .config import Settings
from .db import Store
from .facts import TokenNotFound, facts_from_new_pool, gather_facts, num
from .memo import MemoWriter
from .scorer import RiskReport, prefilter_new_pool, score_facts, verdict_for
from .solana_rpc import WSOL_MINT, SolanaRpc

log = logging.getLogger(__name__)

MAX_WALLET_MINTS = 150  # keeps a whale/exchange wallet from burning hundreds of API calls

STABLES = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
}


@dataclass
class CheckResult:
    facts: dict
    report: RiskReport
    memo: str
    memo_source: str


@dataclass
class WalletRow:
    mint: str
    amount: float
    symbol: str | None = None
    price_usd: float | None = None
    value_usd: float | None = None
    liquidity_usd: float | None = None
    report: RiskReport | None = None
    note: str = ""


@dataclass
class WalletResult:
    owner: str
    sol_balance: float | None
    rows: list[WalletRow] = field(default_factory=list)
    unpriced: int = 0
    total_tokens: int = 0
    truncated: bool = False


class Radar:
    def __init__(self, settings: Settings, cg: CoingeckoClient, rpc: SolanaRpc,
                 memo: MemoWriter, store: Store):
        self.s = settings
        self.cg = cg
        self.rpc = rpc
        self.memo = memo
        self.store = store

    @classmethod
    async def create(cls, settings: Settings) -> "Radar":
        cg = CoingeckoClient(settings.coingecko_api_key, settings.plan)
        rpc = SolanaRpc(settings.solana_rpc_url)
        memo = MemoWriter(settings.gemini_api_key, settings.gemini_model)
        store = await Store(settings.db_path).open()
        return cls(settings, cg, rpc, memo, store)

    async def close(self) -> None:
        await self.cg.close()
        await self.rpc.close()
        await self.store.close()

    # ------------------------------------------------------------------ check
    async def check(self, address: str, with_memo: bool = True) -> CheckResult:
        facts = await gather_facts(self.cg, self.rpc, address)
        report = score_facts(facts)
        if with_memo:
            text, src = await self.memo.write(facts, report)
        else:
            text, src = "", "none"
        return CheckResult(facts, report, text, src)

    # -------------------------------------------------------------- scan loop
    async def scan_once(self) -> dict:
        """One autonomous scan cycle. Returns counters for logging."""
        stats = {"new": 0, "filtered_out": 0, "scored": 0, "errors": 0}
        pools: list[dict] = []
        included: list[dict] = []
        for page in range(1, max(1, self.s.scan_pages) + 1):
            try:
                resp = await self.cg.new_pools(page=page)
            except CoingeckoError as exc:
                log.warning("new_pools page %d failed: %s", page, exc)
                stats["errors"] += 1
                break
            pools += resp.get("data") or []
            included += resp.get("included") or []
        if not pools:
            return stats
        addrs = [(p.get("attributes") or {}).get("address") for p in pools]
        seen = await self.store.seen_pools([a for a in addrs if a])
        deep_budget = self.s.scan_max_deep_checks
        now = int(time.time())
        for pool in pools:
            lite = facts_from_new_pool(pool, included)
            pool_addr = lite["pool"]["address"]
            token = lite["address"]
            if not pool_addr or not token or pool_addr in seen:
                continue
            if token in (WSOL_MINT, *STABLES):
                continue
            stats["new"] += 1
            ok, why = prefilter_new_pool(lite, self.s.scan_min_liquidity_usd)
            row = {"pool_address": pool_addr, "token_address": token, "symbol": lite.get("symbol"),
                   "seen_at": now, "passed_filter": int(ok), "filter_reason": why,
                   "liquidity_usd": lite.get("liquidity_usd"), "age_hours": lite.get("pool_age_hours")}
            if ok and deep_budget > 0:
                deep_budget -= 1
                try:
                    res = await self.check(token, with_memo=False)
                    rep = res.report
                    row.update(score=rep.score, verdict=rep.verdict,
                               symbol=res.facts.get("symbol") or row["symbol"],
                               liquidity_usd=res.facts.get("liquidity_usd"),
                               reasons="; ".join(s.label for s in rep.signals[:3]) or "no rule fired")
                    # Deep check can still reject (e.g. live mint authority).
                    if rep.verdict == "Danger":
                        row["passed_filter"] = 0
                        row["filter_reason"] = f"deep score {rep.score}"
                    stats["scored"] += 1
                except (TokenNotFound, CoingeckoError) as exc:
                    log.info("deep check %s failed: %s", token, exc)
                    stats["errors"] += 1
                    continue  # leave unseen; retried next cycle
            elif not ok:
                stats["filtered_out"] += 1
            else:
                continue  # passed prefilter but no deep budget left: retry next cycle
            await self.store.save_scan(row)
        log.info("scan cycle: %s (Coingecko calls so far %d)", stats, self.cg.calls)
        return stats

    async def build_brief(self, hours: int = 24, mark: bool = True) -> tuple[list[dict], dict]:
        since = int(time.time()) - hours * 3600
        cands = await self.store.brief_candidates(since, self.s.brief_size * 3)
        live: list[dict] = []
        if cands:
            # Re-verify liquidity right now so the brief never shows a token that already rugged.
            data = await self.cg.tokens_multi_all([c["token_address"] for c in cands])
            current = {(d.get("attributes") or {}).get("address"): d.get("attributes") or {}
                       for d in data}
            for c in cands:
                attrs = current.get(c["token_address"])
                liq_now = num(attrs.get("total_reserve_in_usd")) if attrs else None
                if liq_now is None or liq_now < self.s.scan_min_liquidity_usd:
                    continue
                c["liquidity_usd"] = liq_now
                c["emoji"] = verdict_for(c["score"])[1]
                live.append(c)
                if len(live) >= self.s.brief_size:
                    break
        if mark and live:
            await self.store.mark_briefed([c["pool_address"] for c in live])
        return live, await self.store.scan_stats(since)

    # ---------------------------------------------------------------- watches
    async def snapshot(self, address: str) -> tuple[str | None, float | None, float | None]:
        tok = await self.cg.token(address, include_top_pools=False)
        a = (tok.get("data") or {}).get("attributes") or {}
        return a.get("symbol"), num(a.get("total_reserve_in_usd")), num(a.get("price_usd"))

    async def check_watches(self) -> list[dict]:
        watches = await self.store.list_watches()
        if not watches:
            return []
        tokens = sorted({w["token_address"] for w in watches})
        data = await self.cg.tokens_multi_all(tokens)
        current = {(d.get("attributes") or {}).get("address"): d.get("attributes") or {} for d in data}
        alerts = []
        for w in watches:
            a = current.get(w["token_address"])
            if not a:
                continue
            liq, price = num(a.get("total_reserve_in_usd")), num(a.get("price_usd"))
            reasons = []
            if w["base_liquidity"] and liq is not None:
                drop = 100 * (w["base_liquidity"] - liq) / w["base_liquidity"]
                if drop >= self.s.watch_liq_drop_pct:
                    reasons.append(("liquidity", w["base_liquidity"], liq, drop))
            if w["base_price"] and price is not None:
                drop = 100 * (w["base_price"] - price) / w["base_price"]
                if drop >= self.s.watch_price_drop_pct:
                    reasons.append(("price", w["base_price"], price, drop))
            if reasons:
                alerts.append({"watch": w, "reasons": reasons, "liquidity": liq, "price": price})
                await self.store.rebase_watch(w["chat_id"], w["token_address"], liq, price)
        return alerts

    # ----------------------------------------------------------------- wallet
    async def scan_wallet(self, owner: str) -> WalletResult:
        holdings = await self.rpc.token_holdings(owner)
        try:
            sol = await self.rpc.sol_balance(owner)
        except Exception:
            sol = None
        result = WalletResult(owner, sol, total_tokens=len(holdings))
        if not holdings:
            return result
        if len(holdings) > MAX_WALLET_MINTS:
            holdings.sort(key=lambda h: h.mint in STABLES, reverse=True)
            holdings = holdings[:MAX_WALLET_MINTS]
            result.truncated = True
        mints = [h.mint for h in holdings]
        data = await self.cg.tokens_multi_all(mints)
        market = {(d.get("attributes") or {}).get("address"): d.get("attributes") or {} for d in data}
        rows: list[WalletRow] = []
        for h in holdings:
            a = market.get(h.mint)
            row = WalletRow(h.mint, h.amount)
            if a:
                row.symbol = a.get("symbol")
                row.price_usd = num(a.get("price_usd"))
                row.liquidity_usd = num(a.get("total_reserve_in_usd"))
                if row.price_usd is not None:
                    row.value_usd = round(row.price_usd * h.amount, 2)
            else:
                row.note = "no Coingecko market (unpriced: likely spam/airdrop or dead)"
                result.unpriced += 1
            rows.append(row)
        rows.sort(key=lambda r: r.value_usd or 0, reverse=True)
        budget = self.s.wallet_max_scored
        for row in rows:
            if budget <= 0 or row.value_usd is None:
                continue
            if row.mint in STABLES or row.mint == WSOL_MINT:
                row.note = "major asset, not scored"
                continue
            try:
                facts = await gather_facts(self.cg, self.rpc, row.mint, with_ohlcv=False)
                row.report = score_facts(facts)
                budget -= 1
            except (TokenNotFound, CoingeckoError) as exc:
                row.note = f"could not score ({type(exc).__name__})"
        result.rows = rows
        return result
