"""Reads settings from the .env file next to this script. Secrets are never printed."""
import os

HERE = os.path.dirname(os.path.abspath(__file__))

FLAG_DEFAULTS = dict(
    TREND_PULLBACK=True,        # index intraday: Trend Pullback Index Options (NIFTY + SENSEX)
    IMPROVED_15M=True,          # index intraday: Trend Rider 15m (was Improved Rules 15 min), 1R trailing stop
    IMPROVED_1H=False,          # index intraday: Improved Rules 1 hour, 1R trailing stop (switched off)
    TRENDING_EXPIRY=True,       # expiry: Trending Expiry (expiry days)
    HERO_ZERO=True,             # expiry: Hero Zero (expiry days)
    GAMMA_BLAST=True,           # expiry: Gamma Blast (expiry days)
    SWING_INDEX=True,           # index swing: Swing Index Options (9/21 EMA, NIFTY + SENSEX, up to 20 days)
    SWING_STOCK=True,           # stock swing: Momentum Burst Swing (up to 7 days; v2 size shown in the alert)
    BTST_CE=True,               # BTST call buying at 15:20
    BTST_PE=True,               # BTST put buying at 15:20
    BTST_PE_OI_CHECK=False,     # skip BTST puts when NIFTY futures show long unwinding (the "With OI" version)
    STOCKS_BSS=True,            # stock intraday: Best Stock Selection (scans ~190 stocks every 5 minutes)
    STOCKS_SIP=True,            # stock intraday: Stocks-in-Play Momentum
    ORDER_BUTTON=False,         # show a "Place order" button under BUY/SELL alerts (orders only after you tap + confirm)
)


def _read_env_file(path):
    out = {}
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _bool(v, default):
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on", "y")


def load_config(require_secrets=True, path=None):
    env = _read_env_file(path or os.path.join(HERE, ".env"))
    get = lambda k, d=None: os.environ.get(k, env.get(k, d))
    cfg = dict(
        bot_token=get("TELEGRAM_BOT_TOKEN", ""),
        chat_id=get("TELEGRAM_CHAT_ID", ""),
        kite_api_key=get("KITE_API_KEY", ""),
        kite_api_secret=get("KITE_API_SECRET", ""),
        public_url=get("PUBLIC_URL", "").rstrip("/"),          # e.g. http://123.45.67.89:8080
        port=int(get("CALLBACK_PORT", "8080")),
        product=get("ORDER_PRODUCT", "NRML"),                  # NRML (carry) or MIS (intraday)
        data_dir=get("DATA_DIR", os.path.join(HERE, "state")),
        holidays=[x.strip() for x in get("HOLIDAYS", "").split(",") if x.strip()],
        flags={k: _bool(get(k), v) for k, v in FLAG_DEFAULTS.items()},
        # multi-account execution (executor.py): off / paper / live, which strategy groups, and the clients file
        exec_mode=(get("EXEC_MODE", "off") or "off").strip().lower(),
        exec_groups=[g.strip().upper() for g in (get("EXEC_GROUPS", "") or "INDEX_INTRADAY,EXPIRY").split(",") if g.strip()],
        clients_file=get("CLIENTS_FILE", os.path.join(HERE, "clients.json")),
        dashboard_password=get("DASHBOARD_PASSWORD", ""),     # web dashboard at /dashboard; empty = off
        # optional separate "New Enquiries" bot for the website contact form (set with /enquirybot); empty = main bot
        enquiry_bot_token=get("ENQUIRY_BOT_TOKEN", ""),
        enquiry_chat_id=get("ENQUIRY_CHAT_ID", ""),
        # optional separate "Logins" bot: dashboard logins, passwords, portfolio owner / client account messages
        # (set with /loginbot); empty = main bot
        login_bot_token=get("LOGIN_BOT_TOKEN", ""),
        login_chat_id=get("LOGIN_CHAT_ID", ""),
    )
    if cfg["exec_mode"] not in ("off", "paper", "live"):
        raise SystemExit(f"EXEC_MODE must be off, paper or live (not {cfg['exec_mode']!r})")
    # optional: a separate Telegram chat (group / channel) per strategy group; empty = your main chat
    main = cfg["chat_id"]
    cfg["chats"] = {g: get(f"TELEGRAM_CHAT_{g}", "") or main for g in
                    ("INDEX_INTRADAY", "EXPIRY", "STOCK_INTRADAY", "INDEX_SWING", "STOCK_SWING")}
    cfg["chats"]["INDEX_BTST"] = get("TELEGRAM_CHAT_INDEX_BTST", "") or cfg["chats"]["INDEX_INTRADAY"]
    cfg["btst_chat_set"] = bool(get("TELEGRAM_CHAT_INDEX_BTST", ""))
    # optional: a Telegram channel per strategy group that gets a copy of the alerts (on top of the chat above)
    cfg["channels"] = {g: int(c) for g in ("INDEX_INTRADAY", "EXPIRY", "STOCK_INTRADAY", "INDEX_SWING", "STOCK_SWING")
                       if (c := get(f"TELEGRAM_CHANNEL_{g}", ""))}
    if require_secrets:
        missing = [k for k, v in (("TELEGRAM_BOT_TOKEN", cfg["bot_token"]), ("TELEGRAM_CHAT_ID", cfg["chat_id"]),
                                  ("KITE_API_KEY", cfg["kite_api_key"]), ("KITE_API_SECRET", cfg["kite_api_secret"]))
                   if not v]
        if missing:
            raise SystemExit("Fill these in the .env file first: " + ", ".join(missing))
    return cfg
