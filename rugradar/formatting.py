"""Telegram HTML rendering. Every screen that shows Coingecko data carries attribution."""
from __future__ import annotations

from html import escape

from .scorer import RiskReport

ATTRIBUTION = ('<i>Data provided by <a href="https://www.coingecko.com/en/api?utm_source=rugradar'
               '&amp;utm_medium=referral">Coingecko API</a> · onchain data via '
               '<a href="https://www.geckoterminal.com?utm_source=rugradar&amp;utm_medium=referral">'
               'GeckoTerminal</a> · Solana RPC</i>')
DISCLAIMER = "<i>Automated risk screen, not financial advice.</i>"


def usd(v: float | None) -> str:
    if v is None:
        return "n/a"
    if v >= 1_000_000_000:
        return f"${v / 1e9:.2f}B"
    if v >= 1_000_000:
        return f"${v / 1e6:.2f}M"
    if v >= 1_000:
        return f"${v / 1e3:.1f}K"
    if v >= 1:
        return f"${v:,.2f}"
    if v == 0:
        return "$0"
    return f"${v:.3g}" if v >= 0.0001 else f"${v:.2e}"


def pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:+.1f}%"


def flag(v: bool | None, live: str = "LIVE ⚠️", off: str = "revoked ✅") -> str:
    return "unknown" if v is None else (live if v else off)


def age(h: float | None) -> str:
    if h is None:
        return "n/a"
    if h < 1:
        return f"{h * 60:.0f} min"
    if h < 48:
        return f"{h:.1f} h"
    return f"{h / 24:.0f} days"


def a(href: str, text: str) -> str:
    return f'<a href="{escape(href, quote=True)}">{escape(text)}</a>'


def render_check(facts: dict, report: RiskReport, memo: str, memo_source: str) -> str:
    name = escape(f"{facts.get('name') or '?'} ({facts.get('symbol') or '?'})")
    links = facts.get("links", {})
    top10 = facts.get("top10_pct")
    top10_txt = "n/a" if top10 is None else f"{top10:.1f}%"
    lines = [
        f"{report.emoji} <b>{name}</b>",
        f"<b>Rug risk: {report.score}/100 · {report.verdict}</b>",
        f"<code>{escape(facts['address'])}</code>",
        "",
        f"📝 {escape(memo)}",
        f"<i>({'AI memo by Gemini, numbers checked against data' if memo_source == 'gemini' else 'template memo'})</i>",
        "",
        "<b>Why this score</b>",
    ]
    shown = [s for s in report.signals]
    if shown:
        for s in shown[:8]:
            lines.append(f"• +{s.points} {escape(s.label)}")
    else:
        lines.append("• No risk rule fired (0 points).")
    lines += [
        "",
        "<b>Key data</b>",
        f"Price {usd(facts.get('price_usd'))} · 1h {pct(facts.get('price_change_h1'))} · 24h {pct(facts.get('price_change_h24'))}",
        f"Liquidity {usd(facts.get('liquidity_usd'))} · 24h vol {usd(facts.get('volume_24h_usd'))} · FDV {usd(facts.get('fdv_usd'))}",
        f"Market age {age(facts.get('pool_age_hours'))} · pools {facts.get('pool_count', 'n/a')}",
        f"Top 10 holders {top10_txt} · holders {facts.get('holders_count') or 'n/a'}",
        f"Mint authority {flag(facts.get('mint_authority'))} · Freeze {flag(facts.get('freeze_authority'))}",
        f"24h trades: {facts.get('buys_24h', 'n/a')} buys / {facts.get('sells_24h', 'n/a')} sells",
    ]
    if facts.get("token_program") == "token-2022":
        risky = [n for n, k in (("permanent delegate", "permanent_delegate"),
                                ("transfer hook", "transfer_hook"),
                                ("frozen by default", "default_frozen")) if facts.get(k)]
        if facts.get("transfer_fee_bps"):
            risky.append(f"{facts['transfer_fee_bps'] / 100:.2f}% transfer fee")
        lines.append("Token-2022 extensions: " + (escape(", ".join(risky)) + " ⚠️" if risky else "none risky ✅"))
    if facts.get("gt_score") is not None:
        lines.append(f"GeckoTerminal score {facts['gt_score']:.0f}/100")
    if facts.get("data_gaps"):
        lines.append(f"<i>Gaps: {escape('; '.join(facts['data_gaps'][:3]))}</i>")
    src = []
    if "geckoterminal_pool" in links:
        src.append(a(links["geckoterminal_pool"], "Pool chart"))
    if "geckoterminal_token" in links:
        src.append(a(links["geckoterminal_token"], "GeckoTerminal"))
    if "coingecko_coin" in links:
        src.append(a(links["coingecko_coin"], "Coingecko"))
    if "solscan_token" in links:
        src.append(a(links["solscan_token"], "Solscan"))
    lines += ["", "🔗 " + " · ".join(src), f"<i>As of {facts.get('as_of_utc', '')}</i>",
              ATTRIBUTION, DISCLAIMER]
    return "\n".join(lines)


def render_brief_item(i: int, row: dict) -> str:
    sym = escape(row.get("symbol") or "?")
    reasons = escape(row.get("reasons") or "no rule fired")
    link = f"https://www.geckoterminal.com/solana/pools/{row['pool_address']}?utm_source=rugradar&utm_medium=referral"
    return (f"{i}. {row.get('emoji', '')} <b>{sym}</b> · risk {row['score']}/100 · "
            f"liq {usd(row.get('liquidity_usd'))} · age {age(row.get('age_hours'))}\n"
            f"   <code>{escape(row['token_address'])}</code>\n"
            f"   Why: {reasons} · {a(link, 'chart')}")
