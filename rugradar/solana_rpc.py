"""Minimal async Solana JSON-RPC client (no SDK needed).

Used for:
  * /scanwallet  -> getTokenAccountsByOwner (SPL Token + Token-2022 programs)
  * /check       -> getAccountInfo on the mint (live mint / freeze authority straight from chain)
                    getTokenLargestAccounts + getTokenSupply (onchain top-holder concentration,
                    works on every Coingecko plan)
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
WSOL_MINT = "So11111111111111111111111111111111111111112"

_B58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def is_solana_address(value: str) -> bool:
    return bool(value) and bool(_B58.match(value.strip()))


class SolanaRpcError(Exception):
    pass


@dataclass
class Holding:
    mint: str
    amount: float
    decimals: int
    program: str


@dataclass
class MintInfo:
    mint_authority: str | None
    freeze_authority: str | None
    supply: float | None
    decimals: int | None
    program: str | None
    is_token2022: bool = False
    permanent_delegate: bool = False
    transfer_hook: bool = False
    transfer_fee_bps: int | None = None
    default_frozen: bool = False


def parse_mint_extensions(extensions: list | None) -> dict:
    """Summarise Token-2022 extensions that can be used against holders."""
    out = {"permanent_delegate": False, "transfer_hook": False,
           "transfer_fee_bps": None, "default_frozen": False}
    for ext in extensions or []:
        name = ext.get("extension")
        state = ext.get("state") or {}
        if name == "permanentDelegate" and state.get("delegate"):
            out["permanent_delegate"] = True
        elif name == "transferHook" and state.get("programId"):
            out["transfer_hook"] = True
        elif name == "transferFeeConfig":
            fee = (state.get("newerTransferFee") or {}).get("transferFeeBasisPoints")
            if fee is None:
                fee = (state.get("olderTransferFee") or {}).get("transferFeeBasisPoints")
            out["transfer_fee_bps"] = int(fee) if fee is not None else None
        elif name == "defaultAccountState" and state.get("accountState") == "frozen":
            out["default_frozen"] = True
    return out


class SolanaRpc:
    def __init__(self, url: str, timeout: float = 25.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport,
                                       headers={"content-type": "application/json"})
        self._id = 0

    async def close(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, params: list) -> dict:
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        try:
            resp = await self._http.post(self.url, json=payload)
        except httpx.HTTPError as exc:
            raise SolanaRpcError(f"{method}: {exc}") from exc
        if resp.status_code != 200:
            raise SolanaRpcError(f"{method}: HTTP {resp.status_code} {resp.text[:200]}")
        data = resp.json()
        if "error" in data:
            raise SolanaRpcError(f"{method}: {data['error']}")
        return data["result"]

    # ---------------------------------------------------------------- wallet
    async def token_holdings(self, owner: str) -> list[Holding]:
        """All non-zero SPL + Token-2022 balances for a wallet, merged by mint."""
        merged: dict[str, Holding] = {}
        for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
            result = await self.call("getTokenAccountsByOwner", [
                owner, {"programId": program}, {"encoding": "jsonParsed"}])
            for acc in result.get("value", []):
                try:
                    info = acc["account"]["data"]["parsed"]["info"]
                    ta = info["tokenAmount"]
                    amount = float(ta.get("uiAmountString") or ta.get("uiAmount") or 0)
                    mint = info["mint"]
                    decimals = int(ta.get("decimals", 0))
                except (KeyError, TypeError, ValueError):
                    continue
                if amount <= 0:
                    continue
                if mint in merged:
                    merged[mint].amount += amount
                else:
                    merged[mint] = Holding(mint, amount, decimals, program)
        return list(merged.values())

    async def sol_balance(self, owner: str) -> float:
        result = await self.call("getBalance", [owner])
        return result.get("value", 0) / 1e9

    # ------------------------------------------------------------------ mint
    async def mint_info(self, mint: str) -> MintInfo | None:
        result = await self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        value = result.get("value")
        if not value:
            return None
        data = value.get("data")
        if isinstance(data, dict) and data.get("parsed", {}).get("type") == "mint":
            info = data["parsed"]["info"]
            decimals = int(info.get("decimals", 0))
            supply = int(info.get("supply", "0")) / (10 ** decimals) if decimals is not None else None
            return MintInfo(info.get("mintAuthority"), info.get("freezeAuthority"),
                            supply, decimals, value.get("owner"),
                            is_token2022=value.get("owner") == TOKEN_2022_PROGRAM,
                            **parse_mint_extensions(info.get("extensions")))
        return None

    async def largest_holders_share(self, mint: str, top_n: int = 10) -> float | None:
        """Percent of supply held by the largest `top_n` token accounts (onchain)."""
        supply = await self.call("getTokenSupply", [mint])
        total = float(supply["value"].get("uiAmountString") or 0)
        if total <= 0:
            return None
        largest = await self.call("getTokenLargestAccounts", [mint])
        amounts = [float(a.get("uiAmountString") or 0) for a in largest.get("value", [])][:top_n]
        return round(100.0 * sum(amounts) / total, 2)

