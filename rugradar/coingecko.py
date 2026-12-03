"""Async Coingecko onchain (GeckoTerminal) API client.

Plans:
  demo   -> https://api.coingecko.com/api/v3       header x-cg-demo-api-key
  pro    -> https://pro-api.coingecko.com/api/v3   header x-cg-pro-api-key  (Analyst/Lite/Pro/Enterprise)
  public -> https://api.geckoterminal.com/api/v2   no key (same JSON shapes, very low rate limit;
            used automatically when COINGECKO_API_KEY is empty so the bot still runs)

Endpoints that only exist on paid plans raise PaidPlanRequired; callers degrade gracefully.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

NETWORK = "solana"

BASES = {
    "demo": ("https://api.coingecko.com/api/v3", "x-cg-demo-api-key"),
    "pro": ("https://pro-api.coingecko.com/api/v3", "x-cg-pro-api-key"),
    "public": ("https://api.geckoterminal.com/api/v2", None),
}

# Seconds between requests, a little under each plan's published per-minute limit.
MIN_INTERVAL = {"demo": 2.1, "pro": 0.13, "public": 6.5}

# Endpoints marked 💼 (Analyst plan and above) in the Coingecko docs.
PAID_ONLY = ("top_holders", "holders_chart", "megafilter", "top_traders", "/trades/range")

# Max addresses per /tokens/multi call.
MULTI_LIMIT = {"demo": 30, "pro": 50, "public": 30}


class CoingeckoError(Exception):
    pass


class PaidPlanRequired(CoingeckoError):
    """The endpoint needs an Analyst (or higher) Coingecko API plan."""


class NotFound(CoingeckoError):
    pass


class CoingeckoClient:
    def __init__(self, api_key: str = "", plan: str = "demo", timeout: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        if plan in ("demo", "pro") and not api_key:
            plan = "public"
        self.plan = plan
        base, header = BASES[plan]
        self.base = base
        headers = {"accept": "application/json", "user-agent": "rug-radar/1.0"}
        if header:
            headers[header] = api_key
        self._http = httpx.AsyncClient(base_url=base, headers=headers, timeout=timeout,
                                       transport=transport)
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._min_interval = MIN_INTERVAL[plan]
        self.paid_blocked: set[str] = set()  # endpoint kinds we learned are paid-only
        self.calls = 0

    async def close(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ core
    def _path(self, onchain_path: str) -> str:
        """onchain_path is written as on the Coingecko API ('/onchain/networks/...')."""
        if self.plan == "public":
            return onchain_path.replace("/onchain", "", 1)
        return onchain_path

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def get(self, onchain_path: str, params: dict | None = None) -> dict[str, Any]:
        kind = next((k for k in PAID_ONLY if k in onchain_path), None)
        if kind and (self.plan != "pro" or kind in self.paid_blocked):
            raise PaidPlanRequired(f"{kind} needs a Coingecko Analyst plan or higher")
        path = self._path(onchain_path)
        backoff = 4.0
        for attempt in range(4):
            await self._throttle()
            self.calls += 1
            try:
                resp = await self._http.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise CoingeckoError(f"network error: {exc}") from exc
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 429:
                log.warning("Coingecko rate limit hit on %s, backing off %.0fs", path, backoff)
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            if resp.status_code == 404:
                raise NotFound(path)
            body = resp.text[:300]
            if resp.status_code in (401, 403) or "10005" in body:
                if kind:
                    self.paid_blocked.add(kind)
                raise PaidPlanRequired(f"{path}: HTTP {resp.status_code} {body}")
            if resp.status_code >= 500 and attempt < 3:
                await asyncio.sleep(backoff)
                continue
            raise CoingeckoError(f"{path}: HTTP {resp.status_code} {body}")
        raise CoingeckoError(f"{path}: rate limited after retries")

    # ------------------------------------------------------------- endpoints
    async def token(self, address: str, include_top_pools: bool = True) -> dict:
        """Token Data by Token Address (price, FDV, mcap, liquidity, 24h volume, top pools)."""
        params = {"include": "top_pools"} if include_top_pools else None
        return await self.get(f"/onchain/networks/{NETWORK}/tokens/{address}", params)

    async def token_info(self, address: str) -> dict:
        """Token Info: GT score, holders distribution, mint/freeze authority, honeypot, socials."""
        return await self.get(f"/onchain/networks/{NETWORK}/tokens/{address}/info")

    async def token_pools(self, address: str) -> dict:
        """Top Pools by Token Address."""
        return await self.get(f"/onchain/networks/{NETWORK}/tokens/{address}/pools",
                              {"page": 1})

    async def tokens_multi(self, addresses: list[str]) -> dict:
        """Tokens Data by Token Addresses (batched)."""
        joined = ",".join(addresses)
        return await self.get(f"/onchain/networks/{NETWORK}/tokens/multi/{joined}")

    async def tokens_multi_all(self, addresses: list[str]) -> list[dict]:
        out: list[dict] = []
        step = MULTI_LIMIT[self.plan]
        for i in range(0, len(addresses), step):
            chunk = addresses[i:i + step]
            try:
                out.extend((await self.tokens_multi(chunk)).get("data") or [])
            except NotFound:
                continue
        return out

    async def new_pools(self, page: int = 1) -> dict:
        """Latest pools on Solana, with base token info included."""
        return await self.get(f"/onchain/networks/{NETWORK}/new_pools",
                              {"page": page, "include": "base_token,dex"})

    async def pool(self, pool_address: str) -> dict:
        return await self.get(f"/onchain/networks/{NETWORK}/pools/{pool_address}")

    async def pool_ohlcv(self, pool_address: str, timeframe: str = "hour",
                         aggregate: int = 1, limit: int = 24) -> dict:
        """Pool OHLCV chart."""
        return await self.get(
            f"/onchain/networks/{NETWORK}/pools/{pool_address}/ohlcv/{timeframe}",
            {"aggregate": aggregate, "limit": limit, "currency": "usd"})

    async def pool_trades(self, pool_address: str) -> dict:
        """Last 300 trades in the past 24h for a pool."""
        return await self.get(f"/onchain/networks/{NETWORK}/pools/{pool_address}/trades")

    async def top_holders(self, address: str, holders: int = 10) -> dict:
        """💼 Analyst+: Top Token Holders by Token Address."""
        return await self.get(f"/onchain/networks/{NETWORK}/tokens/{address}/top_holders",
                              {"holders": holders})
