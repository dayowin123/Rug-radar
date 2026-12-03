"""Scorer unit tests: synthetic facts for each rule + real fixture data (Coingecko responses
captured 2026-12-02 from the public GeckoTerminal mirror of the Coingecko onchain API)."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from rugradar.facts import merge_facts, parse_ohlcv, parse_token, parse_token_info
from rugradar.scorer import prefilter_new_pool, score_facts, verdict_for

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)


def load(name):
    return json.loads((FIX / name).read_text())


CLEAN = {
    "liquidity_usd": 2_500_000, "pool_age_hours": 9000, "top10_pct": 22.0,
    "mint_authority": False, "freeze_authority": False, "is_honeypot": False,
    "vol_liq_ratio": 1.2, "price_change_h1": 0.5, "price_change_h24": -3.0,
    "buys_24h": 4000, "sells_24h": 3800, "dev_holding_pct": 0.0, "gt_score": 80,
}

RUG = {
    "liquidity_usd": 800, "pool_age_hours": 0.4, "top10_pct": 91.0,
    "mint_authority": True, "freeze_authority": True, "is_honeypot": None,
    "vol_liq_ratio": 75.0, "price_change_h1": -45.0, "price_change_h24": -88.0,
    "buys_24h": 30, "sells_24h": 120, "dev_holding_pct": 35.0, "gt_score": 5,
}


def keys(report):
    return {s.key for s in report.signals}


# ------------------------------------------------------------ verdict bands
@pytest.mark.parametrize("score,verdict", [(0, "Safe"), (29, "Safe"), (30, "Caution"),
                                           (59, "Caution"), (60, "Danger"), (100, "Danger")])
def test_verdict_bands(score, verdict):
    assert verdict_for(score)[0] == verdict


def test_clean_token_is_safe_with_zero_points():
    r = score_facts(CLEAN)
    assert r.score == 0
    assert r.verdict == "Safe"
    assert r.signals == []
    assert r.unknowns == []


def test_obvious_rug_is_danger_and_capped():
    r = score_facts(RUG)
    assert r.verdict == "Danger"
    assert r.score == 100  # raw sum is >100, capped
    assert {"mint_authority", "freeze_authority", "liquidity", "pool_age", "concentration",
            "dev_holding", "vol_liq", "price_crash", "sell_skew", "gt_score"} <= keys(r)


def test_signals_sorted_by_points_and_carry_values():
    r = score_facts(RUG)
    pts = [s.points for s in r.signals]
    assert pts == sorted(pts, reverse=True)
    liq = next(s for s in r.signals if s.key == "liquidity")
    assert liq.value == 800 and liq.points == 25


# ------------------------------------------------------------- single rules
@pytest.mark.parametrize("liq,pts", [(500, 25), (5_000, 18), (20_000, 8), (50_000, 0), (1e6, 0)])
def test_liquidity_tiers(liq, pts):
    r = score_facts({**CLEAN, "liquidity_usd": liq})
    assert r.score == pts


@pytest.mark.parametrize("age,pts", [(0.5, 20), (5, 12), (100, 4), (200, 0)])
def test_pool_age_tiers(age, pts):
    assert score_facts({**CLEAN, "pool_age_hours": age}).score == pts


@pytest.mark.parametrize("top10,pts", [(85, 20), (60, 12), (35, 5), (30, 0)])
def test_concentration_tiers(top10, pts):
    assert score_facts({**CLEAN, "top10_pct": top10}).score == pts


def test_mint_and_freeze_authority():
    assert score_facts({**CLEAN, "mint_authority": True}).score == 25
    assert score_facts({**CLEAN, "freeze_authority": True}).score == 15


def test_honeypot_forces_danger():
    r = score_facts({**CLEAN, "is_honeypot": True})
    assert r.hard_fail and r.verdict == "Danger" and r.score >= 60


def test_zero_sells_pattern():
    r = score_facts({**CLEAN, "buys_24h": 50, "sells_24h": 0})
    assert "no_sells" in keys(r) and r.score == 15


def test_too_few_trades_no_skew_signal():
    r = score_facts({**CLEAN, "buys_24h": 2, "sells_24h": 9})
    assert "sell_skew" not in keys(r)


def test_price_crash_uses_worst_single_rule():
    r = score_facts({**CLEAN, "price_change_h24": -85, "price_change_h1": -40,
                     "drawdown_from_high_pct": -90})
    crash = [s for s in r.signals if s.key == "price_crash"]
    assert len(crash) == 1 and crash[0].points == 15


def test_drawdown_alone_triggers():
    r = score_facts({**CLEAN, "drawdown_from_high_pct": -75})
    assert r.score == 12


def test_unknowns_are_penalised_not_ignored():
    r = score_facts({"liquidity_usd": 1e6, "pool_age_hours": 5000})
    assert set(r.unknowns) >= {"mint_authority", "freeze_authority", "top10_pct"}
    unk = next(s for s in r.signals if s.key == "unknowns")
    assert unk.points == 9  # 3 critical unknowns * 3


def test_score_is_deterministic():
    assert score_facts(RUG).to_dict() == score_facts(RUG).to_dict()


# ---------------------------------------------------------------- prefilter
def test_prefilter():
    assert prefilter_new_pool({"liquidity_usd": None}, 5000)[0] is False
    assert prefilter_new_pool({"liquidity_usd": 1000}, 5000)[0] is False
    assert prefilter_new_pool({"liquidity_usd": 9000, "buys_24h": 40, "sells_24h": 0}, 5000)[0] is False
    assert prefilter_new_pool({"liquidity_usd": 9000, "price_change_h1": -60}, 5000)[0] is False
    assert prefilter_new_pool({"liquidity_usd": 9000, "vol_liq_ratio": 300}, 5000)[0] is False
    assert prefilter_new_pool({"liquidity_usd": 9000, "buys_24h": 40, "sells_24h": 10}, 5000) == (True, "ok")


# ------------------------------------------------------ real fixture tokens
def test_bonk_fixture_scores_safe():
    token = parse_token(load("bonk_token.json"), NOW)
    info = parse_token_info(load("bonk_info.json"))
    facts = merge_facts(token["address"], token, info, None, None, None, [], NOW)
    r = score_facts(facts)
    assert facts["mint_authority"] is False and facts["freeze_authority"] is False
    assert facts["liquidity_usd"] > 1_000_000
    assert r.verdict == "Safe", r.to_dict()
    assert "concentration" in keys(r)  # top-10 holders ~40.6% -> +5


def test_fresh_fixture_scores_risky_and_flags_unknowns():
    token = parse_token(load("fresh_token.json"), NOW)
    info = parse_token_info(load("fresh_info.json"))
    ohlcv = parse_ohlcv(load("fresh_ohlcv.json"))
    facts = merge_facts(token["address"], token, info, ohlcv, None, None, [], NOW)
    r = score_facts(facts)
    assert facts["pool_age_hours"] < 1
    assert facts["liquidity_usd"] == pytest.approx(37223.8, rel=1e-3)  # summed from pools
    assert "mint_authority" in r.unknowns  # Coingecko had no authority data for this one
    assert r.verdict in ("Caution", "Danger")
    assert {"pool_age", "liquidity", "gt_score"} <= keys(r)


def test_onchain_authority_overrides_and_fills_gaps():
    token = parse_token(load("fresh_token.json"), NOW)
    info = parse_token_info(load("fresh_info.json"))
    onchain = {"mint_authority": True, "freeze_authority": False, "top10_accounts_pct": 88.0}
    facts = merge_facts(token["address"], token, info, None, None, onchain, [], NOW)
    assert facts["mint_authority"] is True
    assert facts["sources"]["mint_authority"] == "solana_rpc:getAccountInfo"
    assert facts["top10_pct"] == 88.0
    assert "solana_rpc" in facts["sources"]["top10_pct"]
    r = score_facts(facts)
    assert {"mint_authority", "concentration"} <= keys(r)
    assert "mint_authority" not in r.unknowns


# ---------------------------------------------------- Token-2022 extensions
def test_token2022_extension_rules():
    r = score_facts({**CLEAN, "permanent_delegate": True, "transfer_hook": True,
                     "transfer_fee_bps": 1000, "default_frozen": False})
    assert {"permanent_delegate", "transfer_hook", "transfer_fee"} <= keys(r)
    assert r.score == 25 + 10 + 10
    assert score_facts({**CLEAN, "transfer_fee_bps": 100}).score == 4
    assert score_facts({**CLEAN, "default_frozen": True}).score == 15


def test_parse_mint_extensions():
    from rugradar.solana_rpc import parse_mint_extensions
    exts = [
        {"extension": "permanentDelegate", "state": {"delegate": "Abc"}},
        {"extension": "transferHook", "state": {"authority": None, "programId": "Hook111"}},
        {"extension": "transferFeeConfig", "state": {"newerTransferFee": {"transferFeeBasisPoints": 250}}},
        {"extension": "defaultAccountState", "state": {"accountState": "frozen"}},
        {"extension": "metadataPointer", "state": {"authority": None}},
    ]
    assert parse_mint_extensions(exts) == {"permanent_delegate": True, "transfer_hook": True,
                                           "transfer_fee_bps": 250, "default_frozen": True}
    assert parse_mint_extensions(None)["permanent_delegate"] is False
    # extension present but disabled (null delegate / null program) is not a risk
    off = [{"extension": "permanentDelegate", "state": {"delegate": None}},
           {"extension": "transferHook", "state": {"programId": None}}]
    assert parse_mint_extensions(off) == {"permanent_delegate": False, "transfer_hook": False,
                                          "transfer_fee_bps": None, "default_frozen": False}
