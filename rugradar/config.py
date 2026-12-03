"""Runtime configuration, read once from environment variables (.env supported)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _load_dotenv(path: str = ".env") -> None:
    """Tiny .env loader so we don't need python-dotenv. Existing env vars win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    telegram_bot_token: str = ""
    coingecko_api_key: str = ""
    coingecko_plan: str = "demo"  # demo | pro | public
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    brief_chat_id: str = ""
    db_path: str = "rugradar.sqlite3"

    scan_interval_min: int = 10
    scan_max_deep_checks: int = 6
    scan_pages: int = 1
    scan_min_liquidity_usd: float = 5_000.0
    brief_hour_utc: int = 13
    brief_size: int = 5

    watch_interval_min: int = 5
    watch_liq_drop_pct: float = 30.0
    watch_price_drop_pct: float = 40.0

    wallet_max_scored: int = 8
    utm: str = "?utm_source=rugradar&utm_medium=referral"
    extra: dict = field(default_factory=dict)

    @property
    def plan(self) -> str:
        plan = (self.coingecko_plan or "demo").lower().strip()
        if plan not in {"demo", "pro", "public"}:
            plan = "demo"
        if plan in {"demo", "pro"} and not self.coingecko_api_key:
            # No key -> the keyless public GeckoTerminal mirror of the same onchain API.
            return "public"
        return plan


def load_settings(dotenv_path: str = ".env") -> Settings:
    _load_dotenv(dotenv_path)
    return Settings(
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        coingecko_api_key=os.getenv("COINGECKO_API_KEY", ""),
        coingecko_plan=os.getenv("COINGECKO_PLAN", "demo"),
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash"),
        solana_rpc_url=os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        brief_chat_id=os.getenv("BRIEF_CHAT_ID", ""),
        db_path=os.getenv("DB_PATH", "rugradar.sqlite3"),
        scan_interval_min=_int("SCAN_INTERVAL_MIN", 10),
        scan_max_deep_checks=_int("SCAN_MAX_DEEP_CHECKS", 6),
        scan_pages=_int("SCAN_PAGES", 1),
        scan_min_liquidity_usd=_float("SCAN_MIN_LIQUIDITY_USD", 5_000.0),
        brief_hour_utc=_int("BRIEF_HOUR_UTC", 13),
        brief_size=_int("BRIEF_SIZE", 5),
        watch_interval_min=_int("WATCH_INTERVAL_MIN", 5),
        watch_liq_drop_pct=_float("WATCH_LIQ_DROP_PCT", 30.0),
        watch_price_drop_pct=_float("WATCH_PRICE_DROP_PCT", 40.0),
        wallet_max_scored=_int("WALLET_MAX_SCORED", 8),
    )
