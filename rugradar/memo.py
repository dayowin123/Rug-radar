"""Plain-English memo writer.

Gemini only ever sees the computed facts JSON. Its output is then checked:
every number in the memo must round-match a number in that JSON. If any
number can't be traced (or the call fails), we fall back to a deterministic
template built from the same facts. So no figure in a memo is invented.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from .scorer import RiskReport

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are Rug Radar, a cautious Solana token risk analyst.
Write a short memo (3 to 5 sentences, under 90 words, plain text, no markdown,
no links, no emojis) for a retail trader about the token in FACTS.
Rules:
- Use ONLY numbers that appear in FACTS. Never estimate, convert or compute new numbers.
- Do not invent facts, team details, news or predictions. No price targets. Not financial advice.
- Lead with the verdict and score, then the 2-3 biggest risk signals, then one thing that looks fine if any.
- If a key check is listed under unknowns, say it could not be verified.
"""

# Numbers that are always fine to say (\"top 10\", \"24h\", \"1h\", \"7d\", \"100\" in \"/100\").
ALWAYS_OK = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 24, 30, 40, 50, 100}

_ADDR = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_URL = re.compile(r"https?://\S+")
_NUM = re.compile(r"(?<![A-Za-z])(-?\$?\d[\d,]*(?:\.\d+)?)\s*([KkMmBb](?![a-z]))?")
_MULT = {"k": 1e3, "m": 1e6, "b": 1e9}


def memo_payload(facts: dict, report: RiskReport) -> dict:
    """The exact JSON the LLM sees: display-ready, already-rounded values."""
    def r(v, n=2):
        return round(v, n) if isinstance(v, (int, float)) else v

    return {
        "token": {"name": facts.get("name"), "symbol": facts.get("symbol")},
        "verdict": report.verdict,
        "risk_score_out_of_100": report.score,
        "signals": [{"finding": s.label, "points": s.points, "why": s.detail}
                    for s in report.signals if s.key != "unknowns"],
        "unknowns": report.unknowns,
        "metrics": {
            "price_usd": facts.get("price_usd"),
            "liquidity_usd": r(facts.get("liquidity_usd"), 0),
            "volume_24h_usd": r(facts.get("volume_24h_usd"), 0),
            "fdv_usd": r(facts.get("fdv_usd"), 0),
            "pool_age_hours": r(facts.get("pool_age_hours"), 1),
            "top10_holders_pct": r(facts.get("top10_pct"), 1),
            "largest_holder_pct": r(facts.get("top1_pct"), 1),
            "dev_holding_pct": r(facts.get("dev_holding_pct"), 1),
            "holders_count": facts.get("holders_count"),
            "price_change_1h_pct": r(facts.get("price_change_h1"), 1),
            "price_change_24h_pct": r(facts.get("price_change_h24"), 1),
            "drawdown_from_24h_high_pct": r(facts.get("drawdown_from_high_pct"), 1),
            "buys_24h": facts.get("buys_24h"),
            "sells_24h": facts.get("sells_24h"),
            "volume_to_liquidity": r(facts.get("vol_liq_ratio"), 1),
            "mint_authority_live": facts.get("mint_authority"),
            "freeze_authority_live": facts.get("freeze_authority"),
            "geckoterminal_score": r(facts.get("gt_score"), 0),
            "token_program": facts.get("token_program"),
            "token2022_permanent_delegate": facts.get("permanent_delegate"),
            "token2022_transfer_hook": facts.get("transfer_hook"),
            "token2022_transfer_fee_bps": facts.get("transfer_fee_bps"),
        },
    }


# ------------------------------------------------------------- validation
def _collect_numbers(obj: Any, out: set[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        for raw, suffix in _NUM.findall(_URL.sub(" ", _ADDR.sub(" ", obj))):
            val = _to_float(raw)
            if val is not None:
                out.add(val * _MULT.get((suffix or "").lower(), 1))
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numbers(v, out)


def _to_float(raw: str) -> float | None:
    try:
        return float(raw.replace("$", "").replace(",", ""))
    except ValueError:
        return None


def allowed_numbers(payload: dict) -> set[float]:
    nums: set[float] = set()
    _collect_numbers(payload, nums)
    return nums | {float(x) for x in ALWAYS_OK}


def untraceable_numbers(text: str, allowed: set[float]) -> list[str]:
    """Return every number in `text` that does not round-match an allowed number."""
    bad = []
    clean = _URL.sub(" ", _ADDR.sub(" ", text))
    for raw, suffix in _NUM.findall(clean):
        val = _to_float(raw)
        if val is None:
            continue
        mult = _MULT.get((suffix or "").lower(), 1)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        tol = 0.5 * (10 ** -decimals) * mult * 1.0001
        target = abs(val) * mult
        if not any(abs(abs(a) - target) <= tol or abs(abs(a) - target) <= 1e-9 for a in allowed):
            bad.append(f"{raw}{suffix or ''}")
    return bad


# --------------------------------------------------------------- template
def template_memo(facts: dict, report: RiskReport) -> str:
    name = facts.get("symbol") or facts.get("name") or "This token"
    parts = [f"{name} scores {report.score}/100 on rug risk ({report.verdict})."]
    top = [s for s in report.signals if s.key != "unknowns"][:3]
    if top:
        parts.append("Biggest flags: " + "; ".join(s.label for s in top) + ".")
    else:
        parts.append("None of the risk rules fired on the data available.")
    ok = []
    if facts.get("mint_authority") is False:
        ok.append("mint authority is revoked")
    if facts.get("freeze_authority") is False:
        ok.append("freeze authority is revoked")
    if ok:
        parts.append("On the plus side, " + " and ".join(ok) + ".")
    if report.unknowns:
        nice = {"mint_authority": "mint authority", "freeze_authority": "freeze authority",
                "top10_pct": "holder concentration", "liquidity_usd": "liquidity",
                "pool_age_hours": "market age", "buy_sell_counts": "buy/sell counts"}
        parts.append("Could not verify: " + ", ".join(nice.get(u, u) for u in report.unknowns) + ".")
    parts.append("Not financial advice.")
    return " ".join(parts)


# ----------------------------------------------------------------- Gemini
class MemoWriter:
    def __init__(self, api_key: str = "", model: str = "gemini-3.8-flash", timeout: float = 25.0):
        self.model = model
        self.timeout = timeout
        self._client = None
        if api_key:
            try:
                from google import genai  # google-genai SDK
                self._client = genai.Client(api_key=api_key)
            except Exception as exc:  # SDK missing or bad key format
                log.warning("Gemini disabled: %s", exc)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    async def _generate(self, payload: dict) -> str:
        from google.genai import types
        resp = await self._client.aio.models.generate_content(
            model=self.model,
            contents="FACTS:\n" + json.dumps(payload, ensure_ascii=False),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                max_output_tokens=600,
            ),
        )
        return (resp.text or "").strip()

    async def write(self, facts: dict, report: RiskReport) -> tuple[str, str]:
        """Returns (memo_text, source) where source is 'gemini' or 'template'."""
        payload = memo_payload(facts, report)
        if not self.enabled:
            return template_memo(facts, report), "template"
        try:
            text = await asyncio.wait_for(self._generate(payload), timeout=self.timeout)
        except Exception as exc:
            log.warning("Gemini call failed, using template: %s", exc)
            return template_memo(facts, report), "template"
        if not text:
            return template_memo(facts, report), "template"
        bad = untraceable_numbers(text, allowed_numbers(payload))
        if bad:
            log.warning("Gemini memo had untraceable numbers %s; using template", bad)
            return template_memo(facts, report), "template"
        return text, "gemini"
