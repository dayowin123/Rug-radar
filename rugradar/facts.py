"""Gather every number Rug Radar shows into one flat, JSON-serialisable facts dict.

Parsing helpers are pure so they can be unit-tested against saved API fixtures.
Every fact carries where it came from (`sources`), so each figure is traceable.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from .coingecko import CoingeckoClient, CoingeckoError, NotFound, PaidPlanRequired
from .solana_rpc import SolanaRpc, SolanaRpcError

log = logging.getLogger(__name__)

UTM = "?utm_source=rugradar&utm_medium=referral"


class TokenNotFound(Exception):
    pass


# ------------------------------------------------------------------ helpers
def num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ts(value: str | None) -> datetime | None:
    """Parse API timestamps (ISO-8601, e.g. 2026-12-02T15:33:00Z)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    return None


def yes_no(value: Any) -> bool | None:
    """Coingecko returns 'yes'/'no'/'unknown' (or booleans) for authority/honeypot flags."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("yes", "true"):
            return True
        if v in ("no", "false"):
            return False
    return None


def links_for(address: str, pool_address: str | None, coin_id: str | None) -> dict[str, str]:
    links = {
        "geckoterminal_token": f"https://www.geckoterminal.com/solana/tokens/{address}{UTM}",
        "solscan_token": f"https://solscan.io/token/{address}",
    }
    if pool_address:
        links["geckoterminal_pool"] = f"https://www.geckoterminal.com/solana/pools/{pool_address}{UTM}"
    if coin_id:
        links["coingecko_coin"] = f"https://www.coingecko.com/en/coins/{coin_id}{UTM}"
    return links


# ------------------------------------------------------------- pure parsers
def parse_pool(pool: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    a = pool.get("attributes", {})
    rel = pool.get("relationships", {})
    created = parse_ts(a.get("pool_created_at"))
    pc = a.get("price_change_percentage") or {}
    tx24 = (a.get("transactions") or {}).get("h24") or {}
    tx1 = (a.get("transactions") or {}).get("h1") or {}
    vol = a.get("volume_usd") or {}
    base_id = (((rel.get("base_token") or {}).get("data")) or {}).get("id", "")
    return {
        "address": a.get("address") or pool.get("id", "").split("_", 1)[-1],
        "name": a.get("name"),
        "dex": (((rel.get("dex") or {}).get("data")) or {}).get("id"),
        "base_token": base_id.split("_", 1)[-1] if base_id else None,
        "reserve_usd": num(a.get("reserve_in_usd")),
        "created_at": created.isoformat() if created else None,
        "age_hours": round((now - created).total_seconds() / 3600, 2) if created else None,
        "price_usd": num(a.get("base_token_price_usd")),
        "price_change_m5": num(pc.get("m5")),
        "price_change_h1": num(pc.get("h1")),
        "price_change_h24": num(pc.get("h24")),
        "buys_h24": tx24.get("buys"),
        "sells_h24": tx24.get("sells"),
        "buyers_h24": tx24.get("buyers"),
        "sellers_h24": tx24.get("sellers"),
        "buys_h1": tx1.get("buys"),
        "sells_h1": tx1.get("sells"),
        "volume_h24": num(vol.get("h24")),
        "fdv_usd": num(a.get("fdv_usd")),
        "market_cap_usd": num(a.get("market_cap_usd")),
    }


def parse_token(token_json: dict, now: datetime | None = None) -> dict:
    """Token Data (with include=top_pools) -> core market facts."""
    data = token_json.get("data") or {}
    a = data.get("attributes") or {}
    pools = [parse_pool(p, now) for p in token_json.get("included", []) if p.get("type") == "pool"]
    pools.sort(key=lambda p: p["reserve_usd"] or 0, reverse=True)
    top = pools[0] if pools else None
    ages = [p["age_hours"] for p in pools if p["age_hours"] is not None]
    buys = sum(p["buys_h24"] or 0 for p in pools) if pools else None
    sells = sum(p["sells_h24"] or 0 for p in pools) if pools else None
    liquidity = num(a.get("total_reserve_in_usd"))
    if liquidity is None and pools:
        liquidity = sum(p["reserve_usd"] or 0 for p in pools)
    volume = num((a.get("volume_usd") or {}).get("h24"))
    if volume is None and pools and any(p["volume_h24"] is not None for p in pools):
        volume = sum(p["volume_h24"] or 0 for p in pools)
    return {
        "address": a.get("address"),
        "name": a.get("name"),
        "symbol": a.get("symbol"),
        "coingecko_coin_id": a.get("coingecko_coin_id"),
        "price_usd": num(a.get("price_usd")),
        "fdv_usd": num(a.get("fdv_usd")),
        "market_cap_usd": num(a.get("market_cap_usd")),
        "liquidity_usd": round(liquidity, 2) if liquidity is not None else None,
        "volume_24h_usd": round(volume, 2) if volume is not None else None,
        "vol_liq_ratio": round(volume / liquidity, 2) if volume is not None and liquidity else None,
        "pool_count": len(pools),
        "oldest_pool_age_hours": max(ages) if ages else None,
        "buys_24h": buys,
        "sells_24h": sells,
        "top_pool": top,
        "price_change_h1": top["price_change_h1"] if top else None,
        "price_change_h24": top["price_change_h24"] if top else None,
    }


def parse_token_info(info_json: dict) -> dict:
    a = (info_json.get("data") or {}).get("attributes") or {}
    holders = a.get("holders") or {}
    dist = holders.get("distribution_percentage") or {}
    launch = a.get("launchpad_details") or {}
    return {
        "gt_score": round(num(a.get("gt_score")), 1) if num(a.get("gt_score")) is not None else None,
        "gt_verified": a.get("gt_verified"),
        "holders_count": holders.get("count"),
        "top10_pct": num(dist.get("top_10")),
        "mint_authority_cg": yes_no(a.get("mint_authority")),
        "freeze_authority_cg": yes_no(a.get("freeze_authority")),
        "is_honeypot": yes_no(a.get("is_honeypot")),
        "dev_holding_pct": num(a.get("developer_holding_percentage")),
        "launchpad_graduated": launch.get("completed") if launch else None,
        "launchpad_progress_pct": num(launch.get("graduation_percentage")) if launch else None,
        "twitter": a.get("twitter_handle"),
        "websites": a.get("websites") or [],
        "categories": a.get("categories") or [],
        "name_info": a.get("name"),
        "symbol_info": a.get("symbol"),
    }


def parse_ohlcv(ohlcv_json: dict) -> dict:
    """OHLCV rows are [ts, open, high, low, close, volume], newest first."""
    rows = (((ohlcv_json.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
    if not rows:
        return {}
    rows = sorted(rows, key=lambda r: r[0])
    high = max(r[2] for r in rows)
    last_close = rows[-1][4]
    first_open = rows[0][1]
    out = {"ohlcv_candles": len(rows)}
    if high:
        out["drawdown_from_high_pct"] = round(100.0 * (last_close - high) / high, 2)
    if first_open:
        out["change_over_window_pct"] = round(100.0 * (last_close - first_open) / first_open, 2)
    return out


def parse_top_holders(th_json: dict) -> dict:
    holders = (((th_json.get("data") or {}).get("attributes") or {}).get("holders")) or []
    pcts = [num(h.get("percentage")) or 0 for h in holders]
    if not pcts:
        return {}
    return {"top1_pct": round(pcts[0], 2), "top10_pct_holders": round(sum(pcts[:10]), 2)}


def merge_facts(address: str, token: dict, info: dict | None, ohlcv: dict | None,
                holders: dict | None, onchain: dict | None, gaps: list[str],
                now: datetime | None = None) -> dict:
    """Merge parsed pieces. Onchain (RPC) authority values win over indexed ones."""
    now = now or datetime.now(timezone.utc)
    info = info or {}
    onchain = onchain or {}
    holders = holders or {}
    f: dict[str, Any] = dict(token)
    f["address"] = f.get("address") or address
    f.update({k: v for k, v in info.items() if not k.endswith("_cg")
              and k not in ("name_info", "symbol_info")})
    f["name"] = f.get("name") or info.get("name_info")
    f["symbol"] = f.get("symbol") or info.get("symbol_info")
    sources: dict[str, str] = {
        "market": "coingecko:/onchain/networks/solana/tokens/{address}?include=top_pools",
    }
    if info:
        sources["token_info"] = "coingecko:/onchain/networks/solana/tokens/{address}/info"

    # Mint / freeze authority: chain first, indexed second.
    for key in ("mint_authority", "freeze_authority"):
        chain_val = onchain.get(key)
        if chain_val is not None:
            f[key] = chain_val
            sources[key] = "solana_rpc:getAccountInfo"
        else:
            f[key] = info.get(f"{key}_cg")
            if f[key] is not None:
                sources[key] = "coingecko:token_info"

    # Holder concentration: paid top_holders > token_info distribution > onchain largest accounts.
    if holders.get("top10_pct_holders") is not None:
        f["top10_pct"] = holders["top10_pct_holders"]
        f["top1_pct"] = holders.get("top1_pct")
        sources["top10_pct"] = "coingecko:top_holders"
    elif f.get("top10_pct") is not None:
        sources["top10_pct"] = "coingecko:token_info.holders"
    elif onchain.get("top10_accounts_pct") is not None:
        f["top10_pct"] = onchain["top10_accounts_pct"]
        sources["top10_pct"] = "solana_rpc:getTokenLargestAccounts (includes LP vaults)"
    if ohlcv:
        f.update(ohlcv)
        sources["ohlcv"] = "coingecko:/pools/{pool}/ohlcv/hour"
    if onchain.get("supply") is not None:
        f["onchain_supply"] = onchain["supply"]
    for key in ("token_program", "permanent_delegate", "transfer_hook", "transfer_fee_bps",
                "default_frozen"):
        if key in onchain:
            f[key] = onchain[key]
            sources[key] = "solana_rpc:getAccountInfo (Token-2022 extensions)" \
                if key != "token_program" else "solana_rpc:getAccountInfo"
    if onchain.get("holders_rpc_error"):
        gaps.append("onchain holder check: Solana RPC rate-limited (set a dedicated SOLANA_RPC_URL)")

    top_pool = f.get("top_pool") or {}
    f["pool_age_hours"] = f.get("oldest_pool_age_hours")
    f["links"] = links_for(f["address"], top_pool.get("address"), f.get("coingecko_coin_id"))
    f["sources"] = sources
    f["data_gaps"] = gaps
    f["as_of_utc"] = now.strftime("%Y-%m-%d %H:%M UTC")
    return f


# ---------------------------------------------------------------- gathering
async def _safe(coro, label: str, gaps: list[str]):
    try:
        return await coro
    except PaidPlanRequired:
        gaps.append(f"{label}: needs Coingecko Analyst plan")
    except NotFound:
        gaps.append(f"{label}: not found")
    except (CoingeckoError, SolanaRpcError) as exc:
        log.info("%s failed: %s", label, exc)
        gaps.append(f"{label}: unavailable")
    except Exception as exc:  # never let one source kill the whole check
        log.exception("%s crashed", label)
        gaps.append(f"{label}: error {type(exc).__name__}")
    return None


async def _onchain(rpc: SolanaRpc, address: str, need_holders: bool) -> dict:
    out: dict[str, Any] = {}
    mi = await rpc.mint_info(address)
    if mi:
        out["mint_authority"] = mi.mint_authority is not None
        out["freeze_authority"] = mi.freeze_authority is not None
        out["supply"] = mi.supply
        out["token_program"] = "token-2022" if mi.is_token2022 else "spl-token"
        if mi.is_token2022:
            out["permanent_delegate"] = mi.permanent_delegate
            out["transfer_hook"] = mi.transfer_hook
            out["transfer_fee_bps"] = mi.transfer_fee_bps
            out["default_frozen"] = mi.default_frozen
    if need_holders:
        try:
            out["top10_accounts_pct"] = await rpc.largest_holders_share(address)
        except SolanaRpcError as exc:
            out["holders_rpc_error"] = str(exc)[:80]
    return out


async def gather_facts(cg: CoingeckoClient, rpc: SolanaRpc | None, address: str,
                       with_ohlcv: bool = True) -> dict:
    gaps: list[str] = []
    try:
        token_json = await cg.token(address, include_top_pools=True)
    except NotFound as exc:
        raise TokenNotFound(address) from exc
    token = parse_token(token_json)
    if token.get("address") is None:
        raise TokenNotFound(address)

    info_json = await _safe(cg.token_info(address), "token_info", gaps)
    info = parse_token_info(info_json) if info_json else None

    pool_addr = (token.get("top_pool") or {}).get("address")
    ohlcv = None
    if with_ohlcv and pool_addr:
        oj = await _safe(cg.pool_ohlcv(pool_addr), "ohlcv", gaps)
        ohlcv = parse_ohlcv(oj) if oj else None

    holders = None
    if cg.plan == "pro":
        hj = await _safe(cg.top_holders(address), "top_holders", gaps)
        holders = parse_top_holders(hj) if hj else None
    else:
        gaps.append("top_holders: needs Coingecko Analyst plan (using holder distribution instead)")

    onchain = None
    if rpc is not None:
        need = not (info and info.get("top10_pct") is not None) and not holders
        onchain = await _safe(_onchain(rpc, address, need), "solana_rpc", gaps)

    return merge_facts(address, token, info, ohlcv, holders, onchain, gaps)


def facts_from_new_pool(pool: dict, included: list[dict] | None = None,
                        now: datetime | None = None) -> dict:
    """Lightweight facts for the scanner pre-filter, from one /new_pools row."""
    p = parse_pool(pool, now)
    sym = None
    for inc in included or []:
        if inc.get("type") == "token" and inc.get("id", "").endswith(p["base_token"] or "~"):
            sym = (inc.get("attributes") or {}).get("symbol")
    return {
        "address": p["base_token"],
        "symbol": sym,
        "pool": p,
        "liquidity_usd": p["reserve_usd"],
        "volume_24h_usd": p["volume_h24"],
        "pool_age_hours": p["age_hours"],
        "buys_24h": p["buys_h24"],
        "sells_24h": p["sells_h24"],
        "price_change_h1": p["price_change_h1"],
        "price_change_h24": p["price_change_h24"],
        "vol_liq_ratio": round(p["volume_h24"] / p["reserve_usd"], 2)
        if p["volume_h24"] is not None and p["reserve_usd"] else None,
    }
