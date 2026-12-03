"""Transparent, rule-based rug-risk scorer.

score = sum of rule points, capped at 100. Higher = riskier.
  0-29  Safe     (no major red flags in the data we can see)
  30-59 Caution
  60+   Danger
Every rule that fires records the exact input value and threshold, so the
explanation (and the AI memo) can only repeat numbers that came from data.
Missing inputs add a small 'unknown' penalty instead of being treated as safe.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SAFE_MAX = 29
CAUTION_MAX = 59
UNKNOWN_PENALTY = 3


@dataclass
class Signal:
    key: str
    label: str
    points: int
    value: Any = None
    detail: str = ""


@dataclass
class RiskReport:
    score: int
    verdict: str
    emoji: str
    signals: list[Signal] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    hard_fail: bool = False

    def to_dict(self) -> dict:
        d = asdict(self)
        d["signals"] = [asdict(s) for s in self.signals]
        return d


def verdict_for(score: int) -> tuple[str, str]:
    if score <= SAFE_MAX:
        return "Safe", "🟢"
    if score <= CAUTION_MAX:
        return "Caution", "🟡"
    return "Danger", "🔴"


def _fmt_usd(v: float) -> str:
    if v >= 1_000_000:
        return f"${v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"${v / 1_000:.1f}K"
    return f"${v:,.0f}"


def _tiers(value: float, tiers: list[tuple[float, int]], below: bool) -> int:
    """Return points for the first tier the value falls into."""
    for threshold, pts in tiers:
        if (below and value < threshold) or (not below and value > threshold):
            return pts
    return 0


def score_facts(f: dict) -> RiskReport:
    signals: list[Signal] = []
    unknowns: list[str] = []
    hard_fail = False

    def add(key, label, pts, value=None, detail=""):
        if pts:
            signals.append(Signal(key, label, int(pts), value, detail))

    # 1. Honeypot (Coingecko token info) -------------------------------------------
    if f.get("is_honeypot") is True:
        add("honeypot", "Flagged as honeypot by Coingecko", 40, True,
            "Buys may succeed but sells can be blocked.")
        hard_fail = True

    # 2. Mint authority ---------------------------------------------------------
    mint = f.get("mint_authority")
    if mint is True:
        add("mint_authority", "Mint authority is still live", 25, True,
            "The creator can print unlimited new tokens.")
    elif mint is None:
        unknowns.append("mint_authority")

    # 3. Freeze authority -------------------------------------------------------
    freeze = f.get("freeze_authority")
    if freeze is True:
        add("freeze_authority", "Freeze authority is still live", 15, True,
            "The creator can freeze holders' tokens so they cannot sell.")
    elif freeze is None:
        unknowns.append("freeze_authority")

    # 3b. Token-2022 extensions read from the mint account on Solana ------------
    if f.get("permanent_delegate"):
        add("permanent_delegate", "Token-2022 permanent delegate set", 25, True,
            "A delegate can move or burn tokens from any holder's wallet.")
    if f.get("default_frozen"):
        add("default_frozen", "New token accounts start frozen", 15, True,
            "Holders need the issuer to thaw their account before they can sell.")
    if f.get("transfer_hook"):
        add("transfer_hook", "Token-2022 transfer hook program attached", 10, True,
            "Custom code runs on every transfer and can block sells.")
    fee = f.get("transfer_fee_bps")
    if fee is not None and fee > 0:
        pts = 10 if fee > 500 else 4
        add("transfer_fee", f"Transfer tax of {fee / 100:.2f}% on every transfer", pts, fee,
            ">5% +10, any fee +4.")

    # 4. Liquidity --------------------------------------------------------------
    liq = f.get("liquidity_usd")
    if liq is None:
        unknowns.append("liquidity_usd")
    else:
        pts = _tiers(liq, [(1_000, 25), (10_000, 18), (50_000, 8)], below=True)
        add("liquidity", f"Thin liquidity ({_fmt_usd(liq)})", pts, round(liq, 2),
            "Thresholds: <$1K +25, <$10K +18, <$50K +8.")

    # 5. Pool age ---------------------------------------------------------------
    age = f.get("pool_age_hours")
    if age is None:
        unknowns.append("pool_age_hours")
    else:
        pts = _tiers(age, [(1, 20), (24, 12), (168, 4)], below=True)
        add("pool_age", f"Very new market ({age:.1f}h old)", pts, round(age, 2),
            "Oldest pool age. <1h +20, <24h +12, <7d +4.")

    # 6. Holder concentration ---------------------------------------------------
    top10 = f.get("top10_pct")
    if top10 is None:
        unknowns.append("top10_pct")
    else:
        pts = _tiers(top10, [(80, 20), (50, 12), (30, 5)], below=False)
        add("concentration", f"Top 10 holders own {top10:.1f}% of supply", pts,
            round(top10, 2), ">80% +20, >50% +12, >30% +5.")
    top1 = f.get("top1_pct")
    if top1 is not None:
        pts = _tiers(top1, [(30, 10), (15, 5)], below=False)
        add("whale", f"Largest holder owns {top1:.1f}%", pts, round(top1, 2),
            ">30% +10, >15% +5.")

    dev = f.get("dev_holding_pct")
    if dev is not None:
        pts = _tiers(dev, [(20, 10), (5, 5)], below=False)
        add("dev_holding", f"Developer wallet holds {dev:.1f}%", pts, round(dev, 2),
            ">20% +10, >5% +5.")

    # 7. Volume / liquidity (wash trading or a liquidity pull in progress) ------
    vlr = f.get("vol_liq_ratio")
    if vlr is not None:
        pts = _tiers(vlr, [(50, 10), (10, 5)], below=False)
        add("vol_liq", f"24h volume is {vlr:.1f}x liquidity", pts, round(vlr, 2),
            "Possible wash trading or churn. >50x +10, >10x +5.")

    # 8. Price crash ------------------------------------------------------------
    crash_pts = 0
    crash_val = None
    h24 = f.get("price_change_h24")
    h1 = f.get("price_change_h1")
    dd = f.get("drawdown_from_high_pct")
    if h24 is not None and h24 <= -80:
        crash_pts, crash_val = 15, ("price_change_h24", h24)
    elif h24 is not None and h24 <= -50:
        crash_pts, crash_val = 10, ("price_change_h24", h24)
    if dd is not None and dd <= -70 and crash_pts < 12:
        crash_pts, crash_val = 12, ("drawdown_from_high_pct", dd)
    if h1 is not None and h1 <= -30 and crash_pts < 8:
        crash_pts, crash_val = 8, ("price_change_h1", h1)
    if crash_pts:
        name, v = crash_val
        nice = {"price_change_h24": "in 24h", "price_change_h1": "in 1h",
                "drawdown_from_high_pct": "from its 24h high"}[name]
        add("price_crash", f"Price down {abs(v):.1f}% {nice}", crash_pts, round(v, 2),
            "24h <=-80% +15, <=-50% +10; drawdown <=-70% +12; 1h <=-30% +8.")

    # 9. Sell/buy skew ----------------------------------------------------------
    buys, sells = f.get("buys_24h"), f.get("sells_24h")
    if buys is not None and sells is not None:
        total = buys + sells
        if total >= 20:
            if sells == 0:
                add("no_sells", f"{buys} buys and zero sells in 24h", 15, 0,
                    "Classic honeypot pattern: nobody can sell.")
            else:
                sell_share = sells / total
                if sell_share >= 0.7:
                    add("sell_skew", f"{sell_share * 100:.0f}% of 24h trades are sells", 8,
                        round(sell_share * 100, 1), "Sells >=70% of trades +8.")
    else:
        unknowns.append("buy_sell_counts")

    # 10. GT score (Coingecko/GeckoTerminal trust score), mild weight ----------
    gt = f.get("gt_score")
    if gt is not None and gt < 30:
        add("gt_score", f"Low GeckoTerminal trust score ({gt:.0f}/100)", 5, gt, "<30 +5.")

    # 11. Unknowns: small penalty each, so 'no data' is never read as 'safe' ----
    critical_unknowns = [u for u in unknowns if u in
                         ("mint_authority", "freeze_authority", "liquidity_usd", "top10_pct")]
    if critical_unknowns:
        add("unknowns", f"{len(critical_unknowns)} key check(s) unavailable",
            UNKNOWN_PENALTY * len(critical_unknowns), len(critical_unknowns),
            ", ".join(critical_unknowns))

    total = min(100, sum(s.points for s in signals))
    if hard_fail:
        total = max(total, 60)
    verdict, emoji = verdict_for(total)
    signals.sort(key=lambda s: s.points, reverse=True)
    return RiskReport(total, verdict, emoji, signals, unknowns, hard_fail)


def prefilter_new_pool(f: dict, min_liquidity: float) -> tuple[bool, str]:
    """Cheap scanner gate on /new_pools data alone (no extra API calls)."""
    liq = f.get("liquidity_usd")
    if liq is None or liq < min_liquidity:
        return False, "liquidity below floor"
    buys, sells = f.get("buys_24h") or 0, f.get("sells_24h") or 0
    if buys + sells >= 20 and sells == 0:
        return False, "no sells (honeypot pattern)"
    h1 = f.get("price_change_h1")
    if h1 is not None and h1 <= -50:
        return False, "already crashing"
    vlr = f.get("vol_liq_ratio")
    if vlr is not None and vlr > 100:
        return False, "wash-trading volume"
    return True, "ok"
