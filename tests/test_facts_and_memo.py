"""Parsing (fixtures), memo number-grounding guard, and an offline end-to-end scan cycle."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from rugradar.coingecko import CoingeckoClient, PaidPlanRequired
from rugradar.config import Settings
from rugradar.db import Store
from rugradar.facts import (facts_from_new_pool, merge_facts, parse_ohlcv, parse_token,
                            parse_token_info, parse_top_holders, yes_no)
from rugradar.memo import MemoWriter, allowed_numbers, memo_payload, template_memo, untraceable_numbers
from rugradar.scorer import score_facts

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)


def load(name):
    return json.loads((FIX / name).read_text())


def bonk_facts():
    token = parse_token(load("bonk_token.json"), NOW)
    info = parse_token_info(load("bonk_info.json"))
    return merge_facts(token["address"], token, info, None, None, None, [], NOW)


# ------------------------------------------------------------------ parsing
def test_parse_bonk_token():
    t = parse_token(load("bonk_token.json"), NOW)
    assert t["symbol"] == "Bonk"
    assert t["pool_count"] == 3
    assert t["top_pool"]["reserve_usd"] >= 199_000
    assert t["oldest_pool_age_hours"] > 4000
    assert t["buys_24h"] > 0 and t["sells_24h"] > 0
    assert t["vol_liq_ratio"] == pytest.approx(t["volume_24h_usd"] / t["liquidity_usd"], abs=0.01)


def test_parse_info_fields():
    i = parse_token_info(load("bonk_info.json"))
    assert i["mint_authority_cg"] is False and i["freeze_authority_cg"] is False
    assert i["top10_pct"] == pytest.approx(40.5676)
    assert i["holders_count"] > 1_000_000
    assert i["is_honeypot"] is None  # 'unknown'


def test_yes_no():
    assert yes_no("yes") is True and yes_no("no") is False
    assert yes_no("unknown") is None and yes_no(None) is None and yes_no(True) is True


def test_parse_ohlcv_drawdown():
    rows = {"data": {"attributes": {"ohlcv_list": [
        [3, 5.0, 5.0, 2.0, 2.0, 1], [2, 8.0, 10.0, 7.0, 8.0, 1], [1, 4.0, 9.0, 4.0, 8.0, 1]]}}}
    o = parse_ohlcv(rows)
    assert o["drawdown_from_high_pct"] == -80.0
    assert o["change_over_window_pct"] == -50.0
    assert parse_ohlcv({"data": {"attributes": {"ohlcv_list": []}}}) == {}


def test_parse_top_holders_doc_shape():
    th = {"data": {"attributes": {"holders": [
        {"rank": 1, "percentage": "31.0041"}, {"rank": 2, "percentage": "8.7543"}]}}}
    assert parse_top_holders(th) == {"top1_pct": 31.0, "top10_pct_holders": 39.76}


def test_new_pool_lite_facts():
    data = load("new_pools.json")
    rows = [facts_from_new_pool(p, data.get("included"), NOW) for p in data["data"]]
    assert all(r["address"] for r in rows)
    assert any(r["symbol"] for r in rows)
    assert any(r["liquidity_usd"] is None for r in rows)  # pump.fun bonding-curve pools


def test_links_and_sources_present():
    f = bonk_facts()
    assert f["links"]["geckoterminal_token"].startswith("https://www.geckoterminal.com/solana/tokens/")
    assert f["links"]["coingecko_coin"].startswith("https://www.coingecko.com/en/coins/bonk")
    assert "market" in f["sources"] and "token_info" in f["sources"]


# ------------------------------------------------------- memo grounding guard
def test_memo_guard_accepts_numbers_from_facts():
    f = bonk_facts()
    r = score_facts(f)
    payload = memo_payload(f, r)
    allowed = allowed_numbers(payload)
    liq_m = f"{f['liquidity_usd'] / 1e6:.2f}M"
    text = (f"Bonk scores {r.score}/100 (Safe). Liquidity is about ${liq_m} and the top 10 "
            f"holders own {f['top10_pct']:.1f}% of supply.")
    assert untraceable_numbers(text, allowed) == []


def test_memo_guard_rejects_invented_numbers():
    f = bonk_facts()
    payload = memo_payload(f, score_facts(f))
    bad = untraceable_numbers("Insiders dumped 63.7% last week and liquidity is $9.9M.",
                              allowed_numbers(payload))
    assert "63.7" in bad and "$9.9M" in bad


def test_memo_guard_ignores_addresses_and_urls():
    allowed = allowed_numbers({"x": 1})
    text = "See https://x.com/123456 for DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263."
    assert untraceable_numbers(text, allowed) == []


def test_template_memo_only_uses_report_text():
    f = bonk_facts()
    r = score_facts(f)
    m = template_memo(f, r)
    assert f"{r.score}/100" in m and "Not financial advice" in m
    assert untraceable_numbers(m, allowed_numbers(memo_payload(f, r))) == []


class _FakeWriter(MemoWriter):
    def __init__(self, reply):
        super().__init__(api_key="")
        self._client = object()  # pretend enabled
        self._reply = reply

    async def _generate(self, payload):
        return self._reply


def test_llm_output_with_fake_number_falls_back_to_template():
    f = bonk_facts()
    r = score_facts(f)
    text, src = asyncio.run(_FakeWriter("Bonk will 10x to $0.0042 soon, 77% upside.").write(f, r))
    assert src == "template"


def test_llm_output_grounded_is_kept():
    f = bonk_facts()
    r = score_facts(f)
    reply = f"Bonk scores {r.score}/100, so it reads Safe. Mint and freeze authority are revoked."
    text, src = asyncio.run(_FakeWriter(reply).write(f, r))
    assert src == "gemini" and text == reply


def test_no_gemini_key_uses_template():
    f = bonk_facts()
    text, src = asyncio.run(MemoWriter(api_key="").write(f, score_facts(f)))
    assert src == "template"


# ----------------------------------------------------- client plan handling
def test_plan_selection_and_headers():
    async def go():
        demo = CoingeckoClient("demo-key", "demo")
        pro = CoingeckoClient("pro-key", "pro")
        pub = CoingeckoClient("", "demo")
        try:
            assert demo.base == "https://api.coingecko.com/api/v3"
            assert demo._http.headers["x-cg-demo-api-key"] == "demo-key"
            assert pro.base == "https://pro-api.coingecko.com/api/v3"
            assert pro._http.headers["x-cg-pro-api-key"] == "pro-key"
            assert pub.plan == "public" and pub._path("/onchain/networks/solana/new_pools") == "/networks/solana/new_pools"
        finally:
            for c in (demo, pro, pub):
                await c.close()
    asyncio.run(go())


def test_paid_endpoint_blocked_on_demo_without_network():
    async def go():
        c = CoingeckoClient("k", "demo")
        try:
            with pytest.raises(PaidPlanRequired):
                await c.top_holders("DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
            assert c.calls == 0
        finally:
            await c.close()
    asyncio.run(go())


# ------------------------------------------- offline end-to-end scan + brief
def test_scan_cycle_offline(tmp_path):
    """new_pools -> prefilter -> deep check -> store -> brief, all against fixtures."""
    from rugradar.agent import Radar

    new_pools = load("new_pools.json")
    fresh_tok, fresh_info, ohlcv = load("fresh_token.json"), load("fresh_info.json"), load("fresh_ohlcv.json")
    fresh_addr = fresh_tok["data"]["attributes"]["address"]
    multi = {"data": [fresh_tok["data"]]}
    multi["data"][0]["attributes"]["total_reserve_in_usd"] = "37223.8"

    def handler(req: httpx.Request):
        p = req.url.path
        if p.endswith("/new_pools"):
            return httpx.Response(200, json=new_pools)
        if "/tokens/multi/" in p:
            return httpx.Response(200, json=multi)
        if p.endswith(f"/tokens/{fresh_addr}/info"):
            return httpx.Response(200, json=fresh_info)
        if p.endswith(f"/tokens/{fresh_addr}"):
            return httpx.Response(200, json=fresh_tok)
        if "/ohlcv/" in p:
            return httpx.Response(200, json=ohlcv)
        return httpx.Response(404, json={})

    async def go():
        s = Settings(db_path=str(tmp_path / "t.sqlite3"), scan_min_liquidity_usd=5000)
        cg = CoingeckoClient("k", "demo", transport=httpx.MockTransport(handler))
        cg._min_interval = 0
        store = await Store(s.db_path).open()
        radar = Radar(s, cg, rpc=None, memo=MemoWriter(""), store=store)
        try:
            stats = await radar.scan_once()
            assert stats["new"] >= 10
            assert stats["scored"] >= 1
            again = await radar.scan_once()
            assert again["new"] == 0  # every pool already stored or skipped
            rows, st = await radar.build_brief(mark=False)
            assert st["seen"] >= 10
            for r in rows:
                assert r["token_address"] == fresh_addr
        finally:
            await cg.close()
            await store.close()
    asyncio.run(go())
