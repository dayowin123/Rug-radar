"""Telegram front-end (python-telegram-bot v21, async) + autonomous JobQueue loops."""
from __future__ import annotations

import asyncio
import re
import datetime as dt
import logging
from html import escape

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from . import keepalive
from telegram.ext import (Application, CommandHandler, ContextTypes, Defaults, MessageHandler,
                          filters)

from .agent import Radar
from .coingecko import CoingeckoError
from .config import Settings, load_settings
from .facts import TokenNotFound
from .formatting import ATTRIBUTION, DISCLAIMER, age, render_brief_item, render_check, usd
from .solana_rpc import SolanaRpcError, is_solana_address

log = logging.getLogger("rugradar")

MAX_WATCHES_PER_CHAT = 10

HELP = """<b>🛰 Rug Radar</b> — a Solana token risk agent powered by Coingecko onchain data.

<b>Commands</b>
/check &lt;token address&gt; — rug-risk score 0-100, the reasons, and a short AI memo
/scanwallet &lt;wallet address&gt; — read a wallet's SPL tokens from Solana and rate each one
/watch &lt;token address&gt; — alert me if liquidity or price collapses
/unwatch &lt;token address&gt; — stop watching · /watches — list my watches
/brief — the cleanest new Solana tokens found by the scanner in the last 24h
/status — agent status

Tip: just paste a token address to check it.
Scores: 🟢 Safe 0-29 · 🟡 Caution 30-59 · 🔴 Danger 60+
"""


def _radar(ctx: ContextTypes.DEFAULT_TYPE) -> Radar:
    return ctx.application.bot_data["radar"]


def _arg_address(ctx: ContextTypes.DEFAULT_TYPE) -> str | None:
    if not ctx.args:
        return None
    addr = ctx.args[0].strip()
    return addr if is_solana_address(addr) else None


# ------------------------------------------------------------------ commands
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP)


async def cmd_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE, address: str | None = None) -> None:
    msg = update.effective_message
    address = address or _arg_address(ctx)
    if not address:
        await msg.reply_text("Send a Solana token (mint) address: <code>/check &lt;address&gt;</code>")
        return
    wait = await msg.reply_text("🔎 Pulling Coingecko onchain data and Solana mint state…")
    try:
        res = await _radar(ctx).check(address)
    except TokenNotFound:
        await wait.edit_text("No token market for that address. Treating it as a wallet and scanning it…")
        await _do_scanwallet(update, ctx, address, wait)
        return
    except (CoingeckoError, SolanaRpcError) as exc:
        log.warning("check failed: %s", exc)
        await wait.edit_text("Data source is busy right now (rate limit or outage). Please retry in a minute.")
        return
    await wait.edit_text(render_check(res.facts, res.report, res.memo, res.memo_source))


_GLUED = re.compile(r"^/(check|scanwallet|watch)(?:@\w+)?([1-9A-HJ-NP-Za-km-z]{32,44})$")


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.effective_message.text or "").strip()
    if is_solana_address(text):
        await cmd_check(update, ctx, address=text)


async def on_glued_command(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle commands typed without a space, e.g. /checkSo111..."""
    m = _GLUED.match((update.effective_message.text or "").strip())
    if not m or not is_solana_address(m.group(2)):
        return
    cmd, addr = m.group(1), m.group(2)
    if cmd == "check":
        await cmd_check(update, ctx, address=addr)
    elif cmd == "scanwallet":
        await _do_scanwallet(update, ctx, addr)
    else:
        ctx.args = [addr]
        await cmd_watch(update, ctx)


async def cmd_watch(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    address = _arg_address(ctx)
    if not address:
        await msg.reply_text("Usage: <code>/watch &lt;token address&gt;</code>")
        return
    radar = _radar(ctx)
    chat_id = update.effective_chat.id
    if await radar.store.count_watches(chat_id) >= MAX_WATCHES_PER_CHAT:
        await msg.reply_text(f"You already watch {MAX_WATCHES_PER_CHAT} tokens. /unwatch one first.")
        return
    try:
        symbol, liq, price = await radar.snapshot(address)
    except (TokenNotFound, CoingeckoError):
        await msg.reply_text("Couldn't find a Coingecko market for that token.")
        return
    await radar.store.add_watch(chat_id, address, symbol, liq, price)
    s = radar.s
    await msg.reply_text(
        f"👀 Watching <b>{escape(symbol or address[:6])}</b>\n"
        f"Baseline: liquidity {usd(liq)} · price {usd(price)}\n"
        f"I'll alert you if liquidity drops ≥{s.watch_liq_drop_pct:.0f}% or price drops "
        f"≥{s.watch_price_drop_pct:.0f}% (checked every {s.watch_interval_min} min).\n{ATTRIBUTION}")


async def cmd_unwatch(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    address = _arg_address(ctx)
    if not address:
        await update.effective_message.reply_text("Usage: <code>/unwatch &lt;token address&gt;</code>")
        return
    ok = await _radar(ctx).store.remove_watch(update.effective_chat.id, address)
    await update.effective_message.reply_text("Stopped watching." if ok else "You weren't watching that token.")


async def cmd_watches(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    rows = await _radar(ctx).store.list_watches(update.effective_chat.id)
    if not rows:
        await update.effective_message.reply_text("No watches yet. Use /watch &lt;token address&gt;.")
        return
    lines = ["<b>Your watches</b>"] + [
        f"• {escape(r['symbol'] or '?')} <code>{r['token_address']}</code> · base liq {usd(r['base_liquidity'])}"
        for r in rows]
    await update.effective_message.reply_text("\n".join(lines))


async def cmd_scanwallet(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    owner = _arg_address(ctx)
    if not owner:
        await update.effective_message.reply_text("Usage: <code>/scanwallet &lt;Solana wallet address&gt;</code>")
        return
    await _do_scanwallet(update, ctx, owner)


async def _do_scanwallet(update: Update, ctx: ContextTypes.DEFAULT_TYPE, owner: str, wait=None) -> None:
    msg = update.effective_message
    if wait is None:
        wait = await msg.reply_text("🔎 Reading token accounts from Solana, then pricing and scoring them…")
    try:
        res = await _radar(ctx).scan_wallet(owner)
    except SolanaRpcError as exc:
        log.warning("wallet scan rpc error: %s", exc)
        await wait.edit_text("Solana RPC didn't answer. Check the address or try again shortly.")
        return
    except CoingeckoError:
        await wait.edit_text("Coingecko is rate-limiting right now. Try again in a minute.")
        return
    lines = [f"<b>👛 Wallet scan</b> <code>{owner}</code>"]
    if res.sol_balance is not None:
        lines.append(f"SOL balance: {res.sol_balance:.4f}")
    lines.append(f"SPL tokens held: {res.total_tokens}"
                 + (" (first 150 analysed)" if res.truncated else ""))
    scored = [r for r in res.rows if r.report]
    danger = [r for r in scored if r.report.verdict == "Danger"]
    exposure = sum(r.value_usd or 0 for r in danger)
    if scored:
        lines.append(f"Scored {len(scored)} largest positions · "
                     f"🔴 {len(danger)} Danger ({usd(exposure)} exposed)")
    lines.append("")
    for r in res.rows[:12]:
        sym = escape(r.symbol or r.mint[:6] + "…")
        if r.report:
            top = r.report.signals[0].label if r.report.signals else "no rule fired"
            lines.append(f"{r.report.emoji} <b>{sym}</b> {usd(r.value_usd)} · risk {r.report.score} · "
                         f"{escape(top)}")
        elif r.value_usd is not None:
            lines.append(f"⚪ <b>{sym}</b> {usd(r.value_usd)} · {escape(r.note or 'not scored')}")
    if res.unpriced:
        lines.append(f"\n⚫ {res.unpriced} token(s) have no Coingecko market (often spam airdrops: "
                     f"don't interact with them).")
    lines += ["", "Use /check &lt;mint&gt; for a full memo on any of these.", ATTRIBUTION, DISCLAIMER]
    await wait.edit_text("\n".join(lines))


async def cmd_brief(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    text = await _brief_text(_radar(ctx), mark=False)
    await update.effective_message.reply_text(text)


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    r = _radar(ctx)
    last = ctx.application.bot_data.get("last_scan")
    await update.effective_message.reply_text(
        f"<b>Status</b>\nCoingecko plan: {r.cg.plan} · calls this run: {r.cg.calls}\n"
        f"Gemini memos: {'on (' + escape(r.s.gemini_model) + ')' if r.memo.enabled else 'off (template memos)'}\n"
        f"Scanner: every {r.s.scan_interval_min} min · last cycle: {escape(str(last or 'not yet'))}\n"
        f"Daily brief: {r.s.brief_hour_utc:02d}:00 UTC → {'set' if r.s.brief_chat_id else 'BRIEF_CHAT_ID not set'}")


# ---------------------------------------------------------------------- jobs
async def _brief_text(radar: Radar, mark: bool) -> str:
    rows, stats = await radar.build_brief(mark=mark)
    head = (f"<b>🛰 Rug Radar daily brief</b>\nScanned {stats['seen']} new Solana pools in 24h · "
            f"{stats['passed']} passed the filters · {stats['scored']} deep-scored.")
    if not rows:
        return head + "\n\nNothing clean enough to list right now.\n" + ATTRIBUTION
    body = "\n\n".join(render_brief_item(i + 1, r) for i, r in enumerate(rows))
    return (f"{head}\n\nCleanest new tokens (lowest risk first, liquidity re-checked live):\n\n"
            f"{body}\n\nNew tokens are high risk even when clean. {ATTRIBUTION}\n{DISCLAIMER}")


async def job_scan(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    lock: asyncio.Lock = ctx.application.bot_data["scan_lock"]
    if lock.locked():
        return
    async with lock:
        stats = await _radar(ctx).scan_once()
        ctx.application.bot_data["last_scan"] = (
            f"{dt.datetime.now(dt.timezone.utc):%H:%M UTC} {stats}")


async def job_brief(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    radar = _radar(ctx)
    if not radar.s.brief_chat_id:
        return
    text = await _brief_text(radar, mark=True)
    await ctx.bot.send_message(chat_id=radar.s.brief_chat_id, text=text)


async def job_watches(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        alerts = await _radar(ctx).check_watches()
    except CoingeckoError as exc:
        log.warning("watch check failed: %s", exc)
        return
    for al in alerts:
        w = al["watch"]
        lines = [f"🚨 <b>{escape(w['symbol'] or '?')}</b> alert", f"<code>{w['token_address']}</code>"]
        for kind, before, now, drop in al["reasons"]:
            lines.append(f"• {kind.title()} fell {drop:.1f}%: {usd(before)} → {usd(now)}")
        lines.append(f"<a href=\"https://www.geckoterminal.com/solana/tokens/{w['token_address']}"
                     f"?utm_source=rugradar&amp;utm_medium=referral\">Open chart</a> · /check for a fresh score")
        lines.append(ATTRIBUTION)
        try:
            await ctx.bot.send_message(chat_id=w["chat_id"], text="\n".join(lines))
        except Exception as exc:
            log.warning("could not alert chat %s: %s", w["chat_id"], exc)


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("handler error: %s", ctx.error, exc_info=ctx.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Something went wrong on my side. Please try again.")
        except Exception:
            pass


# --------------------------------------------------------------------- setup
async def _post_init(app: Application) -> None:
    s: Settings = app.bot_data["settings"]
    app.bot_data["radar"] = await Radar.create(s)
    app.bot_data["scan_lock"] = asyncio.Lock()
    jq = app.job_queue
    jq.run_repeating(job_scan, interval=s.scan_interval_min * 60, first=20, name="scan")
    jq.run_repeating(job_watches, interval=s.watch_interval_min * 60, first=60, name="watches")
    if keepalive.self_ping_url():
        jq.run_repeating(keepalive.job_self_ping, interval=600, first=120, name="keepalive")
    jq.run_daily(job_brief, time=dt.time(hour=s.brief_hour_utc, tzinfo=dt.timezone.utc), name="brief")
    await app.bot.set_my_commands([
        ("check", "Rug-risk score for a token"), ("scanwallet", "Rate every token in a wallet"),
        ("watch", "Alert on liquidity/price collapse"), ("unwatch", "Stop a watch"),
        ("watches", "List watches"), ("brief", "Cleanest new tokens (24h)"),
        ("status", "Agent status"), ("help", "How to use")])
    log.info("Rug Radar up. Coingecko plan=%s, Gemini=%s", s.plan, app.bot_data["radar"].memo.enabled)


async def _post_shutdown(app: Application) -> None:
    radar = app.bot_data.get("radar")
    if radar:
        await radar.close()


def build_app(settings: Settings) -> Application:
    defaults = Defaults(parse_mode=ParseMode.HTML,
                        link_preview_options=LinkPreviewOptions(is_disabled=True))
    app = (Application.builder().token(settings.telegram_bot_token).defaults(defaults)
           .post_init(_post_init).post_shutdown(_post_shutdown).build())
    app.bot_data["settings"] = settings
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("watch", cmd_watch))
    app.add_handler(CommandHandler("unwatch", cmd_unwatch))
    app.add_handler(CommandHandler("watches", cmd_watches))
    app.add_handler(CommandHandler("scanwallet", cmd_scanwallet))
    app.add_handler(CommandHandler("brief", cmd_brief))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(MessageHandler(filters.Regex(_GLUED), on_glued_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and fill it in.")
    keepalive.start_health_server()
    build_app(settings).run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
