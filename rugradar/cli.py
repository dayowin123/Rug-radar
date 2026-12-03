"""Terminal entry point, handy for judges and debugging without Telegram.

  python -m rugradar.cli check <token_mint>
  python -m rugradar.cli wallet <wallet_address>
  python -m rugradar.cli scan          # one autonomous scan cycle + print the brief
  python -m rugradar.cli check <mint> --json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys

from .agent import Radar
from .config import load_settings
from .formatting import render_check

_TAG = re.compile(r"<[^>]+>")


def _plain(html: str) -> str:
    return _TAG.sub("", html).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


async def _run(args) -> None:
    settings = load_settings()
    settings.db_path = args.db or settings.db_path
    radar = await Radar.create(settings)
    try:
        if args.cmd == "check":
            res = await radar.check(args.address)
            if args.json:
                print(json.dumps({"facts": res.facts, "report": res.report.to_dict(),
                                  "memo": res.memo, "memo_source": res.memo_source},
                                 indent=2, default=str))
            else:
                print(_plain(render_check(res.facts, res.report, res.memo, res.memo_source)))
        elif args.cmd == "wallet":
            res = await radar.scan_wallet(args.address)
            print(f"Wallet {res.owner}: SOL {res.sol_balance}, {res.total_tokens} SPL tokens, "
                  f"{res.unpriced} unpriced{' (truncated)' if res.truncated else ''}")
            for r in res.rows[:15]:
                risk = f"{r.report.emoji} {r.report.score} {r.report.verdict}" if r.report else r.note
                print(f"  {r.symbol or r.mint[:8]:<12} ${r.value_usd or 0:>12,.2f}  {risk}")
        elif args.cmd == "scan":
            print("scan:", await radar.scan_once())
            rows, stats = await radar.build_brief(mark=False)
            print("24h stats:", stats)
            for r in rows:
                print(f"  {r['symbol']:<10} risk {r['score']:>3}  liq ${r['liquidity_usd']:,.0f}  {r['reasons']}")
        print(f"\n(Coingecko plan: {radar.cg.plan}, API calls: {radar.cg.calls}) "
              "Data provided by Coingecko API / GeckoTerminal.", file=sys.stderr)
    finally:
        await radar.close()


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser(prog="rugradar")
    p.add_argument("cmd", choices=["check", "wallet", "scan"])
    p.add_argument("address", nargs="?")
    p.add_argument("--json", action="store_true")
    p.add_argument("--db", default=None)
    args = p.parse_args()
    if args.cmd in ("check", "wallet") and not args.address:
        p.error("address required")
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
