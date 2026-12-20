"""Trade-alert Telegram bot for the OPTIONS strategies in the daily checks. Runs 24x7 on a small Linux server.

  Index options intraday : Trend Pullback, Trend Rider 15m, Improved Rules 1h      (+ BTST at 15:20, sold 09:20)
  NIFTY / SENSEX expiry  : Trending Expiry, Hero Zero, Gamma Blast
  Stock options intraday : Best Stock Selection, Stocks-in-Play Momentum
  Index options swing    : Swing Index Options (signal after the close, buy next open, stop sent every evening)
  Stock options swing    : Momentum Burst Swing (buy 15:15, up to 7 days; v2 size shown)
  Every alert is its own message, headed with its group and strategy; each group can go to its own chat.

  09:00        morning message with the Kite login link (Zerodha needs one login a day)
  09:20-15:35  scans every 5 minutes, sends WATCH / BUY / STOP MOVED / EXIT alerts
  15:40        end-of-day summary, one message per strategy
Commands: /status /today /pause /resume /report /login /help
Alerts only. Orders are possible ONLY if ORDER_BUTTON=true in .env AND you tap "Place order" AND then "Yes".

usage:  python bot.py            (normally started by the systemd service)
        python replay.py 2026-12-07 2026-12-08     (test mode, prints messages, needs no keys)"""
import os, re, json, asyncio, secrets, logging, datetime as dt
from zoneinfo import ZoneInfo

from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler, ContextTypes, MessageHandler, filters,
                          ChatMemberHandler)

import engine as E
import messages as M
import swing_rules as SW
from config import load_config

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("alertbot")
HERE = os.path.dirname(os.path.abspath(__file__))


def now_ist():
    return dt.datetime.now(IST).replace(tzinfo=None, microsecond=0)


# ---------------------------------------------------------------- saved state (survives restarts)
def _enc(o):
    if hasattr(o, "item"):                 # numpy numbers
        return o.item()
    if isinstance(o, dt.datetime):
        return {"__dt": o.isoformat()}
    if isinstance(o, dt.date):
        return {"__d": o.isoformat()}
    raise TypeError(type(o))


def _dec(o):
    if "__dt" in o:
        return dt.datetime.fromisoformat(o["__dt"])
    if "__d" in o:
        return dt.date.fromisoformat(o["__d"])
    return o


class State:
    def __init__(self, path):
        self.path = path
        self.d = dict(day=None, token=None, token_day=None, nonce=None, paused=False, sent=[], events=[], carry={},
                      entry_px={}, last_scan=None, orders={}, swing={})
        if os.path.exists(path):
            try:
                self.d.update(json.load(open(path, encoding="utf-8"), object_hook=_dec))
            except Exception as ex:
                log.warning("state file unreadable, starting fresh: %s", ex)

    def __getitem__(self, k):
        return self.d[k]

    def __setitem__(self, k, v):
        self.d[k] = v

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.d, f, default=_enc)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)        # holds the day's Kite access token
        except OSError:
            pass

    def new_day(self, day):
        if self.d["day"] != day:
            self.d.update(day=day, sent=[], events=[], nonce=None, orders={},
                          entry_px={k: v for k, v in self.d["entry_px"].items()
                                    if k in self.d["carry"] or k in self.d.get("swing", {})})
            self.save()


# ---------------------------------------------------------------- the bot
LIVE_START = dt.date(2026, 12, 14)                  # first day of the live Telegram record

class AlertBot:
    def __init__(self, cfg):
        from kite_live import KiteSource, TOKENS
        self.cfg, self.flags = cfg, cfg["flags"]
        self.chat = int(cfg["chat_id"])
        self.chats = {g: int(c) for g, c in cfg["chats"].items()}       # strategy group -> chat
        self.channels = dict(cfg.get("channels", {}))                    # strategy group -> channel (extra copy)
        self.allowed = {self.chat, *self.chats.values()}
        self.src = KiteSource(cfg["kite_api_key"], cfg["kite_api_secret"])
        self.TOKENS = TOKENS
        self.state = State(os.path.join(cfg["data_dir"], "state.json"))
        for book in ("swing", "carry"):              # channels show only calls from 14 Dec 2026 on (user, 19 Dec)
            for k in [k for k, v in self.state[book].items() if v["time"].date() < LIVE_START]:
                log.info("drop %s (bought before %s)", k, LIVE_START)
                self.state[book].pop(k, None); self.state["entry_px"].pop(k, None)
        self.state.save()
        self.holidays = {dt.date.fromisoformat(x) for x in cfg["holidays"]}
        self.ctx = {}                 # per-day cache: index history, stock universe
        self.lock = asyncio.Lock()
        from executor import Executor
        self.exec = Executor(cfg)     # copies index intraday + expiry alerts to the client accounts (EXEC_MODE)
        self.app = None

    # -------------------------------------------------------- helpers
    def trading_day(self, d):
        return d.weekday() < 5 and d not in self.holidays

    def mine(self, update: Update):
        return update.effective_chat is not None and update.effective_chat.id == self.chat

    def stock_names(self):
        import stocks as S
        f = self.flags
        return list(S.UNIVERSE["sector"]) if (f.get("STOCKS_BSS") or f.get("STOCKS_SIP") or f.get("SWING_STOCK")) else []

    async def send(self, text, markup=None, chat=None):
        try:
            return await self.app.bot.send_message(chat or self.chat, text, parse_mode=ParseMode.HTML, reply_markup=markup,
                                                   disable_web_page_preview=True)
        except Exception as ex:
            log.error("telegram send failed: %s", ex)

    def login_link(self):
        self.state["nonce"] = secrets.token_urlsafe(16); self.state.save()
        return self.src.login_url(self.state["nonce"])

    # -------------------------------------------------------- login
    async def morning(self, context=None):
        today = now_ist().date()
        if not self.trading_day(today):
            return
        self.state.new_day(today)
        if self.src.logged_in and self.state["token_day"] == today:
            return
        exp = [n for n in ("NIFTY", "SENSEX") if today.weekday() == (1 if n == "NIFTY" else 3)]
        f = self.flags
        on = lambda *k: any(f.get(x) for x in k)
        lines = [("Index intraday", on("TREND_PULLBACK", "IMPROVED_15M", "IMPROVED_1H", "BTST_CE", "BTST_PE")),
                 ("Expiry (" + ", ".join(exp) + ")" if exp else "Expiry (no expiry today)",
                  on("TRENDING_EXPIRY", "HERO_ZERO", "GAMMA_BLAST")),
                 ("Stock intraday", on("STOCKS_BSS", "STOCKS_SIP")), ("Index swing", on("SWING_INDEX")),
                 ("Stock swing", on("SWING_STOCK"))]
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Log in to Kite", url=self.login_link())]])
        sw = self.state["swing"]
        await self.send("☀️ <b>Good morning.</b> Tap below to log in to Kite for today (needed once a day)." + "\n<i>On the phone:</i> if a page says \"You are about to visit\", tap <b>Visit Site</b>." + "\n"
                        "Calls today: " + ", ".join(x for x, ok in lines if ok) + "."
                        + ("\nOpen BTST position(s): exit alert at 09:20." if self.state["carry"] else "")
                        + (f"\nOpen swing positions: {len(sw)} (" + ", ".join(M.contract(e) for e in sw.values()) + ")"
                           if sw else ""), kb)

    async def health(self, request):
        return web.Response(text="ok")

    def _live_path(self, grp="INDEX_INTRADAY"):
        return os.path.join(self.cfg["data_dir"], "live_calls.json" if grp == "INDEX_INTRADAY" else "live_calls_expiry.json")

    def save_live(self, day, grp="INDEX_INTRADAY"):
        """keep a running log of the NIFTY/SENSEX intraday calls (for the website's Live calls section)"""
        try:
            p = self._live_path(grp)
            d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"days": {}}
            evs = [e for e in self.state["events"] if M.group(e["strategy"]) == grp]
            ex = {e["id"].rsplit("|exit", 1)[0] + "|entry": e for e in evs if e["kind"] == "exit"}
            calls = []
            for e in evs:
                if e["kind"] != "entry":
                    continue
                x = ex.get(e["id"]); buy = self.state["entry_px"].get(e["id"]) or e.get("ltp") or e.get("est")
                calls.append(dict(c=M.contract(e), s=e.get("strategy"), t_in=e["time"].strftime("%H:%M"), buy=round(buy, 2) if buy else None,
                                  t_out=x["time"].strftime("%H:%M") if x else None,
                                  exit=round(x.get("ltp") or x.get("est") or 0, 2) if x else None,
                                  pnl=round(x["pnl"]) if x and x.get("pnl") is not None else None,
                                  why=M.EXIT_WHY.get(x.get("reason"), x.get("reason") or "") if x else "open"))
            notes = [e["text"].split(" (")[0] for e in evs if e["kind"] == "info" and e.get("text")]
            d["days"][day.isoformat()] = dict(calls=calls, note="No trade - " + "; ".join(notes) if not calls and notes
                                              else "" if calls else "No trade today")
            tmp = p + ".tmp"; json.dump(d, open(tmp, "w", encoding="utf-8"), indent=1); os.replace(tmp, p)
        except Exception as ex:
            log.warning("save live calls: %s", ex)

    async def live_calls(self, request):
        p = self._live_path()
        d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"days": {}}
        return web.json_response(d, headers={"Cache-Control": "no-cache"})

    async def kite_callback(self, request: web.Request):
        q = request.query
        if not self.state["nonce"] or q.get("state") != self.state["nonce"]:
            return web.Response(status=403, text="This login link is old. Send /login in Telegram for a new one.")
        if q.get("status") != "success" or not q.get("request_token"):
            return web.Response(status=400, text="Kite login was not completed.")
        if not await self.finish_login(q["request_token"]):
            return web.Response(status=500, text="Kite login failed. Try /login again in Telegram.")
        return web.Response(text="Logged in to Kite. You can close this page and go back to Telegram.")

    async def finish_login(self, request_token):
        """turn the request_token from Kite's login page into today's session (PC page or phone message)"""
        try:
            token = await asyncio.to_thread(self.src.create_session, request_token)
        except Exception as ex:
            log.error("kite session failed: %s", type(ex).__name__)
            await self.send("❌ Kite login failed (the link is used once and works for a few minutes). "
                            "Send /login and try again.")
            return False
        today = now_ist().date()
        self.state.d.update(token=token, token_day=today, nonce=None); self.state.save()
        await self.send("✅ Kite login OK. Getting today's data ready...")
        asyncio.create_task(self.prepare_day())
        return True

    async def on_text(self, update: Update, context):
        """phone login: after logging in on the phone, the browser shows 'can't reach this page'.
        The user copies that page's address and sends it here; it holds the one-time request_token."""
        if not self.mine(update) or not update.message or not update.message.text:
            return
        txt = update.message.text
        tk = re.fullmatch(r"\s*([0-9]{5,12}:[A-Za-z0-9_-]{30,})\s*", txt)
        wkind, wts = getattr(self, "_side_wait", ("", 0))
        if tk and wkind and dt.datetime.now().timestamp() - wts < 600:
            self._side_wait = ("", 0)
            try:
                await update.message.delete()                 # don't leave the token sitting in the chat
            except Exception:
                pass
            await self._connect_side_bot(update, tk.group(1), wkind); return
        if tk:
            try:
                await update.message.delete()
            except Exception:
                pass
            await update.message.reply_text("That looks like a bot token - I deleted it. To connect it, send /loginbot "
                                            "(logins) or /enquirybot (website enquiries) first, then paste the token."); return
        m = re.search(r"request_token=([A-Za-z0-9]+)", txt)
        if not m:
            await update.message.reply_text("Send /help for the commands. To log in from the phone: /login")
            return
        st = re.search(r"[?&]state=([A-Za-z0-9_-]+)", txt)
        if st and self.state["nonce"] and st.group(1) != self.state["nonce"]:
            await update.message.reply_text("That login link is old. Send /login and log in again.")
            return
        try:
            await update.message.delete()           # don't keep the one-time token in the chat
        except Exception:
            pass
        await self.send("🔑 Got your login link. Logging in to Kite...")
        await self.finish_login(m.group(1))

    async def prepare_day(self):
        today = now_ist().date()
        try:
            await asyncio.to_thread(self._prepare, today)
            msg = "Ready. I will scan every 5 minutes from 09:20."
            n_st = len(self.ctx.get("stock_hist", {}) or self.ctx.get("stock_daily", {}))
            if n_st:
                msg += f" Stock options ON ({n_st} stocks loaded)."
            await self.send(msg)
        except Exception as ex:
            log.exception("prepare failed")
            await self.send(f"⚠️ Could not load data from Kite ({type(ex).__name__}). I will retry at the next scan.")

    def _prepare(self, today):
        names = self.stock_names()
        f = self.flags
        self.src.load_instruments(names)
        ctx = dict(day=today, idx={})
        need_daily = f.get("SWING_INDEX") or f.get("SWING_STOCK")
        for n in ("NIFTY", "SENSEX"):
            h = self.src.history(self.TOKENS[n], today, 60)
            atr, closes = E.daily_from_5min(h)
            ctx["idx"][n] = dict(atr=atr, closes=closes, hist=h[["ts", "open", "high", "low", "close"]].reset_index(drop=True),
                                 daily=self.src.daily(self.TOKENS[n], today, 400) if need_daily else None)
        if f.get("SWING_STOCK") and names:
            ctx["stock_daily"] = {}
            for n in names:
                tok = self.src.eq_tokens.get(n)
                if tok:
                    try:
                        ctx["stock_daily"][n] = self.src.daily(tok, today, 130)
                    except Exception as ex:
                        log.warning("daily %s: %s", n, ex)
            nd = ctx["idx"]["NIFTY"]["daily"]
            ctx["mb"] = SW.MBContext(today, ctx["stock_daily"], nd.set_index("date").close,
                                     lots={n: self.src.lots[n] for n in names if n in self.src.lots},
                                     expiries={n: self.src.expiries[n] for n in names if n in self.src.expiries},
                                     strikes=self.src.strikes, holidays=tuple(self.holidays),
                                     known=[e for e in self.state["swing"].values() if e["strategy"] == "Momentum Burst Swing"])
            ctx["mb_open"] = SW.mb_open_names(ctx["mb"])
        if names and (f.get("STOCKS_BSS") or f.get("STOCKS_SIP")):
            ctx["stock_hist"] = {}
            for n in names:
                tok = self.src.eq_tokens.get(n)
                if tok:
                    try:
                        ctx["stock_hist"][n] = self.src.history(tok, today, 35)
                    except Exception as ex:
                        log.warning("history %s: %s", n, ex)
            ctx["stock_today"] = {}
        self.ctx = ctx

    # -------------------------------------------------------- scanning
    async def scan(self, context=None):
        now = now_ist(); today = now.date()
        if not self.trading_day(today) or not (dt.time(9, 20) <= now.time() <= dt.time(15, 36)):
            return
        self.state.new_day(today)
        if not self.src.logged_in or self.state["token_day"] != today:
            if now.time() < dt.time(9, 21) or (now.time() < dt.time(10, 31) and now.minute % 30 == 0):
                await self.send("⚠️ Not logged in to Kite today - no scanning. Send /login.")
            return
        if self.state["paused"]:
            return
        async with self.lock:
            try:
                if self.ctx.get("day") != today:
                    await asyncio.to_thread(self._prepare, today)
                events = await asyncio.to_thread(self._compute, now, "index")
                for e in sorted(events, key=lambda x: x["time"]):     # index alerts go out first, before the slow stock scan
                    if e["id"] not in self.state["sent"] and not e.get("quiet"):
                        await self.deliver(e, now)
                self.state.save()
                events = await asyncio.to_thread(self._compute, now, "stocks")
            except Exception as ex:
                log.exception("scan failed")
                if "token" in str(ex).lower() or type(ex).__name__ == "TokenException":
                    self.src.logged_in = False
                    await self.send("⚠️ Kite session expired. Send /login to log in again.")
                return
            self.state["last_scan"] = now
            for e in sorted(events, key=lambda x: x["time"]):
                if e["id"] in self.state["sent"] or e.get("quiet"):
                    continue
                await self.deliver(e, now)
            self.state.save()

    UNDER = {"NIFTY": "NSE:NIFTY 50", "SENSEX": "BSE:SENSEX", "BANKNIFTY": "NSE:NIFTY BANK"}

    async def fast_watch(self, context=None):
        """every 15 s: if an open intraday call's stoploss is touched, send the EXIT at once (don't wait for the 5-min scan)"""
        now = now_ist()
        if not self.trading_day(now.date()) or not (dt.time(9, 20) <= now.time() <= dt.time(15, 30))                 or not self.src.logged_in or self.state["token_day"] != now.date() or self.state["paused"]:
            return
        sent = set(self.state["sent"]); evs = self.state["events"]; opn = []
        for e in evs:
            if e["kind"] != "entry" or e.get("swing") or e.get("stop") is None or e["side"] not in ("CE", "PE")                     or M.group(e["strategy"]) not in ("INDEX_INTRADAY", "STOCK_INTRADAY", "EXPIRY")                     or e["time"].date() != now.date() or not e["id"].endswith("|entry"):
                continue
            key = e["id"][:-len("|entry")]
            if key + "|exit" in sent:
                continue
            trails = [t for t in evs if t["kind"] == "trail" and t["id"].startswith(key + "|trail|") and t.get("stop") is not None]
            opn.append((e, key, trails[-1]["stop"] if trails else e["stop"], bool(trails)))
        if not opn:
            return
        # rule 19 Dec: intraday calls close ONLY at the premium stoploss listed in the channel (see _premium_watch),
        # a target or the time exit - never on the spot-chart stop. The time exit is sent here for calls still open.
        for e, key, stop, trailed in opn:
            last = dt.time(15, 20) if e["strategy"] == "Hero Zero" else dt.time(15, 15)
            if now.time() >= last and key + "|exit" not in self.state["sent"]:
                x = {k: v for k, v in e.items() if k in ("strategy", "name", "side", "strike", "expiry", "lot", "sym", "stock")}
                x.update(id=key + "|exit", time=now.replace(tzinfo=None), kind="exit", spot=float(e.get("spot") or 0),
                         entry_spot=e.get("spot"), reason=f"time exit {last:%H:%M}", prem_exit=True)
                await self.deliver(x, now)
        await self._premium_watch(opn, now)
        self.state.save()

    async def _premium_watch(self, opn, now):
        """option premium touches T1/T2/T3... -> 'Target N reached' at once and SL moves to the previous target
        (T1 -> SL at cost); very near the next target (85% of the way) -> SL moves up to the last target reached.
        If the premium then falls to that SL -> EXIT at once."""
        hit = self.state.d.setdefault("targets_hit", {}); psl = self.state.d.setdefault("prem_sl", {})
        rows = []
        for e, key, *_ in opn:
            if key + "|exit" in self.state["sent"]:
                continue
            buy = self.state["entry_px"].get(e["id"]) or e.get("est")
            sl0 = M.option_at(e, e.get("stop"), buy) if buy else None
            es = self.src.symbol(e.get("sym"))
            if buy and sl0 is not None and buy > sl0 and es:
                rows.append((e, key, buy, buy - sl0, es, sl0, e.get("target") is not None))   # fixed target: SL only
        if not rows:
            return
        try:
            q = await asyncio.to_thread(self.src.kite.ltp, list({f"{r[4][0]}:{r[4][1]}" for r in rows}))
        except Exception as ex:
            log.warning("premium watch ltp: %s", ex); return
        t = now.replace(tzinfo=None)
        for e, key, buy, r, es, sl0, fixed in rows:
            ltp = (q.get(f"{es[0]}:{es[1]}") or {}).get("last_price")
            if not ltp:
                continue
            eid = e["id"]; frac = (ltp - buy) / r + 1e-9; k = int(frac)
            # SL = previous target once a target is touched; = the last target once price is VERY NEAR the next one
            NEAR = 0.85                                    # within 15% of 1R (about 3 points on NIFTY)
            new_sl = buy + int(frac - NEAR) * r if frac >= 1 else None
            if fixed:
                new_sl = None
            if new_sl is not None and (k > hit.get(eid, 0) or new_sl > psl.get(eid, 0) + 0.01):
                tgt = k > hit.get(eid, 0)
                if tgt:
                    hit[eid] = k
                psl[eid] = max(psl.get(eid, 0), new_sl)
                x = {f: v for f, v in e.items() if f in ("strategy", "name", "side", "strike", "expiry", "lot", "sym", "stock")}
                x.update(id=f"{key}|trail|p{k}" if tgt else f"{key}|trail|h{int(frac - NEAR)}", time=t, kind="trail",
                         prem=True, opt_entry=buy, opt_r=r, opt_stop=psl[eid], stop=None,
                         text=(f"Target {k} reached" if tgt else f"Near Target {k + 1}")
                              + f" (premium Rs {ltp:,.2f}). Stoploss moved to premium Rs {psl[eid]:,.2f}.")
                if tgt:
                    x["target_no"] = k
                else:
                    x["near"] = k + 1
                log.info("premium %s %s at %s, SL %s", key, f"T{k}" if tgt else "half-step", ltp, psl[eid])
                await self.deliver(x, now)
            elif ltp <= (self._posted_sl(eid, buy) or sl0) and key + "|exit" not in self.state["sent"]:
                trailed = eid in psl                       # premium SL = the stoploss shown in the channel
                x = {f: v for f, v in e.items() if f in ("strategy", "name", "side", "strike", "expiry", "lot", "sym", "stock")}
                spot = None
                try:
                    spot = (await asyncio.to_thread(self.src.kite.ltp, [self.UNDER.get(e["name"], "NSE:" + e["name"])])
                            ).popitem()[1]["last_price"]
                except Exception:
                    pass
                x.update(id=key + "|exit", time=t, kind="exit", spot=float(spot or e.get("spot") or 0),
                         entry_spot=e.get("spot"), reason="trail stop" if trailed else "stop", prem_exit=True)
                log.info("premium SL hit %s at %s (SL %s)", key, ltp, max(psl.get(eid, sl0), sl0))
                await self.deliver(x, now)

    def _compute(self, now, part="all"):
        today = now.date(); ev = []
        if part == "stocks":
            return self._compute_stocks(now)
        for n in ("NIFTY", "SENSEX"):
            bars = self.src.today_bars(self.TOKENS[n], now)
            ix = self.ctx["idx"][n]
            exps = self.src.expiries.get(n) or E.default_expiries(today, self.holidays)[n]
            oi = None
            if self.flags.get("BTST_PE_OI_CHECK") and now.time() >= dt.time(15, 15):
                if "oi" not in self.ctx:
                    mexp = max(e for e in (self.src.expiries.get("NIFTY") or [today]) if e.month == today.month) \
                        if self.src.expiries.get("NIFTY") else today
                    self.ctx["oi"] = self.src.nifty_oi_label(today, mexp)
                oi = self.ctx["oi"]
            d = E.IndexDay(name=n, day=today, bars=bars, atr=ix["atr"], prev_closes=ix["closes"], expiries=exps,
                           lot=self.src.lots.get(n, 0), oi_label=oi, holidays=tuple(self.holidays), hist=ix["hist"])
            ev += E.all_index_events(d, self.flags)
            for pid, pos in list(self.state["carry"].items()):
                if pos["name"] == n and pos["time"].date() < today and pos["strategy"].startswith("BTST"):
                    ev += E.btst_exit(pos, d)
            if self.flags.get("SWING_INDEX") and ix["daily"] is not None:
                ev += SW.index_swing(n, ix["daily"], bars, today, SW.monthly_expiries(exps), lot=self.src.lots.get(n, 0),
                                     holidays=tuple(self.holidays))
            if n == "NIFTY":
                self.ctx["nifty_last"] = float(bars.close.iloc[-1]) if len(bars) else None
        return ev if part == "index" else ev + self._compute_stocks(now)

    def _compute_stocks(self, now):
        ev = []; fetched = set()
        if "stock_hist" in self.ctx and now.time() >= dt.time(9, 25):
            ev += self._stock_events(now, fetched)
        if "mb" in self.ctx:
            ev += self._mb_events(now, fetched)
        return ev

    def _mb_events(self, now, fetched):
        intra = {}
        for n in self.ctx.get("mb_open", []):
            if n not in fetched and n in self.src.eq_tokens:
                try:
                    self.ctx.setdefault("stock_today", {})[n] = self.src.today_bars(self.src.eq_tokens[n], now)
                except Exception as ex:
                    log.warning("bars %s: %s", n, ex)
            if n in self.ctx.get("stock_today", {}):
                intra[n] = self.ctx["stock_today"][n]
        snap = self.ctx.get("mb_snap")
        if snap is None and now.time() >= SW.T_DECIDE and self.ctx.get("nifty_last"):
            snap = self.src.quotes(self.ctx["stock_daily"].keys())
            snap["__NIFTY__"] = dict(close=self.ctx["nifty_last"])
            snap["__time__"] = now.replace(second=0)
            self.ctx["mb_snap"] = snap
        return SW.mb_events(self.ctx["mb"], now, snap, intra)

    def _stock_events(self, now, fetched):
        import stocks as S
        today = now.date()
        open_names = {e["name"] for e in self.state["events"] if e["kind"] == "entry" and e.get("stock")}
        closed = {e["name"] for e in self.state["events"] if e["kind"] == "exit" and e.get("stock")}
        live = open_names - closed
        scan_all = now.time() <= dt.time(13, 5)          # after the last entry time only open trades need fresh data
        for n, h in self.ctx["stock_hist"].items():
            if scan_all or n in live:
                try:
                    self.ctx["stock_today"][n] = self.src.today_bars(self.src.eq_tokens[n], now)
                    fetched.add(n)
                except Exception as ex:
                    log.warning("bars %s: %s", n, ex)
        some = next(iter(self.ctx["stock_hist"]), None)
        exps = self.src.expiries.get(some) if some else None
        exp = S.stock_expiry(today, exps) if exps else None
        strikes = {n: self.src.strikes.get((n, exp), []) for n in self.ctx["stock_hist"]} if exp else {}
        U = S.Universe(today, self.ctx["stock_today"], self.ctx["stock_hist"],
                       lots={n: self.src.lots[n] for n in self.ctx["stock_hist"] if n in self.src.lots} or None,
                       expiries=exps, strikes={k: v for k, v in strikes.items() if v})
        return S.all_stock_events(U, self.flags)

    def _log_call(self, e):
        """every entry / exit exactly as posted in the Telegram channels (all strategies) -> data_dir/calls.jsonl.
        The daily-check reports are built from this file: real Kite option prices at the alert, the channel's exits."""
        try:
            if e["kind"] == "entry":
                px = self.state["entry_px"].get(e["id"])
            else:
                px = e.get("ltp") or e.get("est")
            row = dict(day=e["time"].date().isoformat(), time=e["time"].strftime("%H:%M"), id=e["id"], kind=e["kind"],
                       strategy=e.get("strategy"), group=M.group(e.get("strategy") or ""), contract=M.contract(e),
                       side=e.get("side"), lot=e.get("lot"), price=round(px, 2) if px else None, real=e.get("ltp") is not None,
                       bid=e.get("bid"), ask=e.get("ask"), spot=e.get("spot"), reason=e.get("reason"),
                       entry_px=e.get("entry_px"), pnl=round(e["pnl"]) if e.get("pnl") is not None else None)
            with open(os.path.join(self.cfg["data_dir"], "calls.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str) + "\n")
        except Exception as ex:
            log.warning("call log: %s", ex)

    def _log_fill(self, e, es, now, late):
        """record the best bid / ask at the alert (entry) and exit -> data_dir/fills.jsonl. Real buys fill near the ask,
        real sells near the bid; the reports can use this instead of the last traded price. Never affects the alert."""
        try:
            q = self.src.depth(es) or {}
            bid, ask = q.get("bid"), q.get("ask")
            row = dict(day=now.date().isoformat(), at=now.strftime("%H:%M:%S"), signal=e["time"].strftime("%H:%M"), late=bool(late),
                       id=e["id"], kind=e["kind"], strategy=e.get("strategy"), contract=f"{es[0]}:{es[1]}",
                       ltp=e.get("ltp"), bid=bid, ask=ask, last_trade=q.get("ltt"),
                       spread_pct=round((ask - bid) / ((ask + bid) / 2) * 100, 2) if bid and ask else None)
            e["bid"], e["ask"] = bid, ask
            with open(os.path.join(self.cfg["data_dir"], "fills.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            log.info("bid/ask %s %s: bid %s ask %s ltp %s", e["kind"], es[1], bid, ask, e.get("ltp"))
        except Exception as ex:
            log.warning("bid/ask log: %s", ex)

    def _price_at(self, es, t):
        """option price at the alert time (1-min close) - used when an alert goes out late (catch-up after login/restart)"""
        try:
            k = f"{es[0]}:{es[1]}"
            tok = self.src.kite.ltp([k])[k]["instrument_token"]
            t = t.replace(tzinfo=None, second=0, microsecond=0)
            bars = self.src.kite.historical_data(tok, t, t + dt.timedelta(minutes=3), "minute")
            if bars:
                log.info("late alert %s priced at %s close %s", k, t, bars[0]["close"])
                return float(bars[0]["close"])
        except Exception as ex:
            log.warning("price at %s: %s", t, ex)
        return None

    def _posted_sl(self, eid, buy):
        """the latest premium stoploss shown in the channel for this call (initial SL, trails, premium trails)"""
        evs = self.state["events"]
        en = next((x for x in evs if x["id"] == eid), None) or self.state["swing"].get(eid)
        if not en or not buy or M.group(en["strategy"]) not in ("INDEX_INTRADAY", "STOCK_INTRADAY", "EXPIRY"):
            return None
        key = eid[:-len("|entry")]
        c = [M.option_at(en, en.get("stop"), buy) if en.get("stop") is not None else None,
             self.state.d.get("prem_sl", {}).get(eid)]
        c += [t.get("opt_stop") for t in evs if t["kind"] == "trail" and t["id"].startswith(key + "|trail|")]
        c = [v for v in c if v]
        return max(c) if c else None

    async def deliver(self, e, now):
        if e["kind"] in ("trail", "target", "exit") and "|" in e["id"]:   # trade already closed -> never update it again
            key = e["id"].split("|trail|")[0].split("|target")[0].rsplit("|exit", 1)[0]
            if key + "|exit" in self.state["sent"]:
                log.info("skip %s - trade already closed", e["id"])
                if e["id"] not in self.state["sent"]:
                    self.state["sent"].append(e["id"])
                return
        if e["kind"] == "exit" and e.get("reason") in ("stop", "trail stop") and not e.get("prem_exit")                 and not e.get("swing") and M.group(e.get("strategy") or "") in ("INDEX_INTRADAY", "STOCK_INTRADAY", "EXPIRY"):
            log.info("skip spot stop %s - closes only at the posted premium SL", e["id"])
            return
        es = self.src.symbol(e.get("sym"))
        entry_ev = e.pop("entry_ev", None)                 # swing exits carry their entry (for the P&L after a restart)
        if e["kind"] in ("entry", "exit") and es:
            late = (now.replace(tzinfo=None) - e["time"].replace(tzinfo=None)).total_seconds() > 240
            e["ltp"] = await asyncio.to_thread(self._price_at, es, e["time"]) if late else None
            if not e["ltp"]:
                e["ltp"] = await asyncio.to_thread(self.src.ltp, es)
            await asyncio.to_thread(self._log_fill, e, es, now, late)
        if e["kind"] == "entry":
            self.state["entry_px"][e["id"]] = e.get("ltp") or e.get("est")
            if e["strategy"].startswith("BTST"):
                self.state["carry"][e["id"]] = {k: v for k, v in e.items()}
            if e.get("swing"):
                self.state["swing"][e["id"]] = {k: v for k, v in e.items()}
        if e["kind"] == "exit":
            eid = e["id"].replace("|exit", "|entry")
            ep = self.state["entry_px"].get(eid) or (entry_ev or {}).get("est"); xp = e.get("ltp") or e.get("est")
            slp = self._posted_sl(eid, ep) if e.get("reason") in ("stop", "trail stop") else None
            if slp and xp and (xp < slp or e.get("prem_exit")):   # stoploss exit = the SL price posted in the channel
                log.info("exit %s at posted SL %.2f (last %.2f)", e["id"], slp, xp)
                xp = e["ltp"] = round(slp, 2)
            self.state["swing"].pop(eid, None)
            e["entry_px"] = ep
            if ep and xp:
                e["pnl"] = M.pnl(ep, xp, e["lot"], e["name"] == "SENSEX", e.get("stock", False))
                e["pnl_est"] = e.get("ltp") is None
            self.state["carry"].pop(eid, None)
        if e["kind"] in ("entry", "exit"):
            await asyncio.to_thread(self._log_call, e)
        quiet = False
        if e["kind"] == "trail" and not e.get("prem"):     # new stop also as an option price
            eid = e["id"].split("|trail|")[0] + "|entry"
            en = next((x for x in self.state["events"] if x["id"] == eid), None) or self.state["swing"].get(eid)
            if en:
                e["opt_stop"] = M.option_at(en, e.get("stop"), self.state["entry_px"].get(eid), e["time"])
                e.setdefault("expiry", en.get("expiry"))
                e.setdefault("lot", en.get("lot"))
                e["opt_entry"] = self.state["entry_px"].get(eid) or en.get("est")
                sl0 = M.option_at(en, en.get("stop"), e["opt_entry"])      # first stoploss -> 1R in option rupees
                if e["opt_entry"] and sl0 is not None and e["opt_entry"] > sl0 and e.get("opt_stop"):
                    e["opt_r"] = e["opt_entry"] - sl0
                    k = int((e["opt_stop"] - e["opt_entry"]) / e["opt_r"] + 1e-6) + 1   # SL = best - 1R -> best >= entry + k R
                    hit = self.state.d.setdefault("targets_hit", {})
                    if k > hit.get(eid, 0):
                        e["target_no"] = k; hit[eid] = k
                psl = self.state.d.setdefault("prem_sl", {})
                if e.get("opt_stop") is not None and eid in psl:
                    if e["opt_stop"] <= psl[eid] + 0.01:
                        quiet = True                       # premium-touch trail already moved the SL higher
                    else:
                        psl[eid] = e["opt_stop"]
        text = M.fmt(e)
        if now - e["time"] > dt.timedelta(minutes=12):
            text = f"<i>(late alert - this happened at {e['time']:%H:%M}, check the price before acting)</i>\n" + text
        markup = None
        if self.flags.get("ORDER_BUTTON") and e["kind"] in ("entry", "exit") and es:
            i = len(self.state["events"])
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(
                ("Place BUY order" if e["kind"] == "entry" else "Place SELL order"), callback_data=f"o|{i}")]])
        self.state["sent"].append(e["id"])
        self.state["events"].append(e)
        if e["kind"] in ("entry", "exit", "info") and M.group(e["strategy"]) in ("INDEX_INTRADAY", "EXPIRY"):
            self.save_live(e["time"].date(), M.group(e["strategy"]))
        note = None
        if e["kind"] in ("entry", "exit") and self.exec.active:      # client orders go out before the alert messages
            try:
                note = await self.exec.handle(e, now)
            except Exception:
                log.exception("executor failed")
                note = "⚠️ <b>Copying this alert to the client accounts FAILED.</b> Check the broker apps. /clients"
        if quiet:
            return
        await self.send(text, markup, self.chats.get(M.group(e["strategy"])))
        ctext = M.channel_fmt(e)
        if ctext and M.group(e["strategy"]) in self.channels:
            await self.send(ctext, None, self.channels[M.group(e["strategy"])])
        if note:
            await self.send(note)                                     # owner's chat only, never the channels

    # -------------------------------------------------------- order button (off unless ORDER_BUTTON=true)
    # -------------------------------------------------------- separate groups: add the bot to a group, pick what it gets
    async def on_added(self, update: Update, context):
        """the bot was added to a group: ask the owner (in the main chat) which alerts this group should get"""
        cm = update.my_chat_member
        if cm is None:
            return
        log.info("chat member update: %s %s -> %s by %s", cm.chat.type, cm.chat.id, cm.new_chat_member.status,
                 cm.from_user.id if cm.from_user else None)
        if cm.chat.type not in ("group", "supergroup", "channel"):
            return
        if cm.new_chat_member.status not in ("member", "administrator") or cm.from_user is None \
                or cm.from_user.id != self.chat:
            return
        await self.ask_group(cm.chat)

    async def cmd_setup(self, update: Update, context):
        """/setup typed inside a group (by the owner): ask which alerts go there"""
        ch, u = update.effective_chat, update.effective_user
        log.info("/setup in %s %s by %s", ch.type if ch else None, ch.id if ch else None, u.id if u else None)
        if ch is None or u is None or u.id != self.chat:
            return
        if ch.type not in ("group", "supergroup"):
            await update.message.reply_text("Type /setup inside the group that should get alerts."); return
        await update.message.reply_text("Check your Sunny Alerts chat - I asked there which alerts go here.")
        await self.ask_group(ch)

    async def ask_group(self, chat):
        gid = chat.id
        k = "c" if chat.type == "channel" else "g"
        groups = [g for g in M.GROUPS if g != "INDEX_BTST"]
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(M.GROUP_LABEL[g], callback_data=f"g|{g}|{gid}|{k}")]
                                   for g in groups] + [[InlineKeyboardButton("Nothing", callback_data=f"g|-|{gid}|{k}")]])
        await self.send(("Channel" if k == "c" else "Group") + f" <b>{M.escape(chat.title or str(gid))}</b>: "
                        "Which alerts should go there? (tap one; type /setup in the group again for a second kind)", kb)

    async def set_group(self, q, grp, gid, kind="g"):
        from save_token import set_env
        if grp == "-":
            await q.edit_message_text("OK - nothing goes there."); return
        gid = int(gid)
        if kind == "c":                                  # channel: an extra copy, the group keeps its alerts
            set_env(f"TELEGRAM_CHANNEL_{grp}", str(gid))
            self.channels[grp] = gid
            await q.edit_message_text(f"Done: {M.GROUP_LABEL[grp]} alerts now also go to that channel "
                                      "(your group still gets them).")
            await self.send(f"From now on {M.GROUP_LABEL[grp]} alerts come here.", chat=gid)
            return
        set_env(f"TELEGRAM_CHAT_{grp}", str(gid))
        self.chats[grp] = gid; self.allowed.add(gid)
        if grp == "INDEX_INTRADAY" and not self.cfg.get("btst_chat_set"):
            self.chats["INDEX_BTST"] = gid               # BTST follows index intraday unless set on its own
        await q.edit_message_text(f"Done: {M.GROUP_LABEL[grp]} alerts now go to that group.")
        await self.send(f"From now on {M.GROUP_LABEL[grp]} alerts come here.", chat=gid)

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if update.effective_chat is None or update.effective_chat.id not in self.allowed:
            await q.answer(); return
        await q.answer()
        if q.data.startswith("g|"):
            if update.effective_chat.id == self.chat:
                _, grp, gid, *k = q.data.split("|"); await self.set_group(q, grp, gid, k[0] if k else "g")
            return
        if q.data.startswith("k|"):                                     # /killall confirmation
            if update.effective_chat.id != self.chat:
                return
            if q.data != "k|yes":
                await q.edit_message_text("Cancelled - nothing was closed."); return
            await q.edit_message_text("Closing every open client position...")
            await self.send(await self.exec.kill_all(self._price_of))
            return
        if not self.flags.get("ORDER_BUTTON"):
            await q.edit_message_reply_markup(None); return
        act, i = q.data.split("|"); i = int(i)
        evs = self.state["events"]
        if i >= len(evs):
            await q.edit_message_reply_markup(None); return
        e = evs[i]; es = self.src.symbol(e.get("sym"))
        side = "BUY" if e["kind"] == "entry" else "SELL"
        if now_ist() - e["time"] > dt.timedelta(minutes=20):
            await q.edit_message_reply_markup(None)
            await self.send("This alert is older than 20 minutes - no order button any more."); return
        if act == "o":
            ltp = await asyncio.to_thread(self.src.ltp, es) if es else None
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"Yes, {side}", callback_data=f"c|{i}"),
                                        InlineKeyboardButton("No", callback_data=f"x|{i}")]])
            await self.send(f"Confirm: <b>{side} {e['lot']} x {es[1] if es else '?'}</b> ({es[0] if es else ''}), "
                            f"LIMIT about {('2% above' if side == 'BUY' else '2% below')} the price now "
                            f"(Rs {ltp:,.2f}), product {self.cfg['product']}." if ltp else "No live price - cannot place.",
                            kb if ltp else None)
        elif act == "c":
            if str(i) in self.state["orders"]:
                await q.edit_message_text("Already placed."); return
            ltp = await asyncio.to_thread(self.src.ltp, es)
            try:
                oid = await asyncio.to_thread(self.src.place_order, es, side, e["lot"], self.cfg["product"], ltp)
                self.state["orders"][str(i)] = oid; self.state.save()
                await q.edit_message_text(f"✅ Order sent to Zerodha: {side} {e['lot']} {es[1]}. Order id {oid}. "
                                          "Check it in the Kite app.")
            except Exception as ex:
                await q.edit_message_text(f"❌ Order NOT placed: {ex}")
        else:
            await q.edit_message_text("Cancelled - no order placed.")

    # -------------------------------------------------------- commands
    async def cmd_help(self, update: Update, context):
        if not self.mine(update):
            return
        await update.message.reply_text(
            "Commands:\n/status - login, pause, last scan\n/today - today's alerts\n/pause - stop alerts\n"
            "/resume - start alerts again\n/report - today's PDF\n/login - new Kite login link\n"
            "/clients - client accounts, P&L, open trades\n/killall - exit every open client position\n"
            "/stopclient NAME - no new entries for one client\n/startclient NAME - allow entries again\n"
            "/enquirybot TOKEN - send website enquiries through a separate bot\n"
            "/loginbot TOKEN - send dashboard logins / passwords through a separate bot")

    # -------------------------------------------------------- separate side bots: "New Enquiries" and "Logins"
    SIDE = {
        "enquiry": dict(env="ENQUIRY", cmd="enquirybot", what="website enquiries",
                        hello="✅ <b>New Enquiries bot is connected.</b>\nEvery enquiry from the momemtumhunt.com contact form will come here."),
        "login": dict(env="LOGIN", cmd="loginbot", what="dashboard logins, passwords and portfolio owner / client account messages",
                      hello="✅ <b>Logins bot is connected.</b>\nDashboard passwords, who logged in, password changes and "
                            "portfolio owner / client account messages will come here - not to Sunny Alerts."),
    }

    async def cmd_enquirybot(self, update: Update, context):
        await self._side_cmd(update, context, "enquiry")

    async def cmd_loginbot(self, update: Update, context):
        await self._side_cmd(update, context, "login")

    async def _side_cmd(self, update, context, kind):
        """/enquirybot or /loginbot <token>  (or alone: paste the token next, or retry). The token message is deleted at once.
        Only your own chat can use it; the new bot sends only to YOU (found by your Telegram user id)."""
        if not self.mine(update):
            return
        from save_token import set_env
        sd = self.SIDE[kind]
        args = context.args or []
        if args and args[0].lower() == "off":
            set_env(f"{sd['env']}_BOT_TOKEN", ""); set_env(f"{sd['env']}_CHAT_ID", "")
            self.cfg[f"{kind}_bot_token"] = self.cfg[f"{kind}_chat_id"] = ""
            await self.send(f"{sd['what'].capitalize()} now come to this chat again."); return
        if args:
            try:
                await update.message.delete()                 # don't leave the token sitting in the chat
            except Exception:
                pass
            tok = args[0].strip()
            if not re.fullmatch(r"[0-9]{5,12}:[A-Za-z0-9_-]{30,}", tok):
                await self.send("That doesn't look like a bot token (it should look like 123456789:AA...). Nothing changed."); return
        else:
            tok = self.cfg.get(f"{kind}_bot_token", "")
            if not tok:
                self._side_wait = (kind, dt.datetime.now().timestamp())
                await self.send("OK - now paste the token from BotFather (Ctrl+V) as your next message and press Enter.\n"
                                "(It looks like 123456789:AA... I delete that message right away.)"); return
        await self._connect_side_bot(update, tok, kind)

    async def _connect_side_bot(self, update, tok, kind):
        import aiohttp
        from save_token import set_env
        sd = self.SIDE[kind]
        if tok in (self.cfg.get("bot_token"), *(self.cfg.get(f"{k}_bot_token") for k in self.SIDE if k != kind)):
            await self.send("That token belongs to a bot that is already in use - create a NEW bot in BotFather. Nothing changed."); return
        me_id = update.effective_user.id if update.effective_user else None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(f"https://api.telegram.org/bot{tok}/getMe") as r:
                    info = await r.json()
                if not info.get("ok"):
                    await self.send("Telegram did not accept that token - copy it again from BotFather. Nothing changed."); return
                uname = info["result"].get("username", "")
                async with s.get(f"https://api.telegram.org/bot{tok}/getUpdates", params={"timeout": 0}) as r:
                    ups = (await r.json()).get("result", [])
        except Exception as ex:
            await self.send(f"Could not reach Telegram ({type(ex).__name__}) - try again in a minute."); return
        set_env(f"{sd['env']}_BOT_TOKEN", tok); self.cfg[f"{kind}_bot_token"] = tok
        chat = next((str(u["message"]["chat"]["id"]) for u in reversed(ups)
                     if u.get("message", {}).get("from", {}).get("id") == me_id
                     and u["message"]["chat"].get("type") == "private"), "")
        if not chat:
            await self.send(f"Token saved for @{M.escape(uname)}.\nNow open @{M.escape(uname)} in Telegram, press <b>Start</b> "
                            f"(or send it hi), then come back here and send /{sd['cmd']} (no token needed)."); return
        set_env(f"{sd['env']}_CHAT_ID", chat); self.cfg[f"{kind}_chat_id"] = chat
        await self.dash.notify_side(kind, sd["hello"])
        await self.send(f"Done: {sd['what']} now go to @{M.escape(uname)}. (Send /{sd['cmd']} off to undo.)")

    # -------------------------------------------------------- client accounts (executor.py)
    async def _price_of(self, sym):
        es = self.src.symbol(sym)
        return await asyncio.to_thread(self.src.ltp, es) if es else None

    async def cmd_clients(self, update: Update, context):
        if self.mine(update):
            await update.message.reply_text(self.exec.overview(), parse_mode=ParseMode.HTML)

    async def cmd_killall(self, update: Update, context):
        if not self.mine(update):
            return
        n = len(self.exec.st["pos"])
        if not n:
            await update.message.reply_text("No open client positions."); return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Yes, exit ALL", callback_data="k|yes"),
                                    InlineKeyboardButton("No", callback_data="k|no")]])
        await update.message.reply_text(f"Exit {n} open trade(s) in EVERY client account now ({self.exec.shown_mode})?",
                                        reply_markup=kb)

    async def cmd_stopclient(self, update: Update, context, stop=True):
        if not self.mine(update):
            return
        name = " ".join(context.args or []).strip()
        if not name:
            await update.message.reply_text(f"Usage: /{'stop' if stop else 'start'}client NAME  (names: /clients)"); return
        await update.message.reply_text(self.exec.set_stopped(name, stop), parse_mode=ParseMode.HTML)

    async def cmd_startclient(self, update: Update, context):
        await self.cmd_stopclient(update, context, stop=False)

    async def cmd_status(self, update: Update, context):
        if not self.mine(update):
            return
        st = self.state
        on = [k for k, v in self.flags.items() if v]
        await update.message.reply_text(
            f"Kite login today: {'yes' if self.src.logged_in and st['token_day'] == now_ist().date() else 'NO - send /login'}\n"
            f"Alerts: {'PAUSED' if st['paused'] else 'on'}\n"
            f"Last scan: {st['last_scan'].strftime('%d %b %H:%M') if st['last_scan'] else '-'}\n"
            f"Open BTST: {len(st['carry'])}\nOpen swing: {len(st['swing'])}"
            + "".join(f"\n  - {e['strategy']}: {M.contract(e)} (since {e['time']:%d %b})" for e in st["swing"].values())
            + f"\nAlerts sent today: {len(st['sent'])}\nSwitched on: {', '.join(on)}"
            + f"\nClient execution: {self.exec.shown_mode} ({len(self.exec.clients)} clients, "
              f"{len(self.exec.st['pos'])} open trades) - /clients")

    async def cmd_today(self, update: Update, context):
        if not self.mine(update):
            return
        lines = []
        for e in self.state["events"]:
            if e["kind"] in ("entry", "exit"):
                px = e.get("ltp") or e.get("est")
                lines.append(f"{e['time']:%H:%M} {'BUY ' if e['kind'] == 'entry' else 'EXIT'} {M.contract(e)} "
                             f"{'@ ' + format(px, ',.2f') if px else ''}"
                             + (f"  {M.money(e['pnl'])}" if e.get("pnl") is not None else ""))
        await update.message.reply_text("\n".join(lines) if lines else "No trades today yet.")

    async def cmd_pause(self, update: Update, context):
        if self.mine(update):
            self.state["paused"] = True; self.state.save()
            await update.message.reply_text("Paused. No alerts until /resume.")

    async def cmd_resume(self, update: Update, context):
        if self.mine(update):
            self.state["paused"] = False; self.state.save()
            await update.message.reply_text("Alerts are on again.")

    async def cmd_login(self, update: Update, context):
        if self.mine(update):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("Log in to Kite", url=self.login_link())]])
            await update.message.reply_text("Tap to log in to Kite:" + "\n<i>On the phone:</i> if a page says \"You are about to visit\", tap <b>Visit Site</b>.", reply_markup=kb,
                                            parse_mode=ParseMode.HTML)

    async def cmd_report(self, update: Update, context):
        if not self.mine(update):
            return
        import report_pdf
        day = self.state["day"] or now_ist().date()
        path = await asyncio.to_thread(report_pdf.build, day, self.state["events"],
                                       os.path.join(self.cfg["data_dir"], "reports"))
        with open(path, "rb") as f:
            await update.message.reply_document(f, filename=os.path.basename(path))

    async def live_update(self, context=None):
        """every 30 min: live option price of each open call, posted to the channels (nothing if no open call)"""
        today = now_ist().date()
        if not self.channels or not self.trading_day(today) or self.state["day"] != today or not self.src.logged_in:
            return
        evs = self.state["events"]
        closed = {e["id"].rsplit("|exit", 1)[0] + "|entry" for e in evs if e["kind"] == "exit"}
        for grp, ch in self.channels.items():
            rows = []
            today_ids = {e["id"] for e in evs}
            older = [e for k, e in self.state["swing"].items() if k not in today_ids and k not in closed]   # swing calls from earlier days
            for e in evs + older:
                if e["kind"] != "entry" or e["id"] in closed or M.group(e["strategy"]) != grp:
                    continue
                buy = self.state["entry_px"].get(e["id"]) or e.get("ltp") or e.get("est")
                es = self.src.symbol(e.get("sym")) if e.get("sym") else None
                now = await asyncio.to_thread(self.src.ltp, es) if es else None
                if buy and now:
                    pl = M.pnl(buy, now, e["lot"], e["name"] == "SENSEX", e.get("stock", False) or grp.startswith("STOCK"))
                    rows.append(f"{M.escape(e['name'])} {e['strike']:g} {e['side']}: <b>Rs {now:,.2f}</b> "
                                f"(buy {buy:,.2f})\n"
                                f"   {'\U0001F7E2 Profit' if pl > 0 else '\U0001F534 Loss'} for 1 lot: <b>{M.money(pl)}</b>")
            if rows:
                await self.send(f"\U0001F4CA <b>Live update ({now_ist():%H:%M})</b>\n" + "\n".join(rows), chat=ch)

    async def end_of_day(self, context=None):
        today = now_ist().date()
        if not self.trading_day(today) or self.state["day"] != today:
            return
        self.save_live(today); self.save_live(today, "EXPIRY")
        evs = self.state["events"]
        strats = []
        for e in evs + list(self.state["swing"].values()):
            if e["kind"] in ("entry", "exit") and e["strategy"] not in strats:
                strats.append(e["strategy"])
        tot = 0
        for s in strats:                                    # one message per strategy, to that strategy's chat
            ent = [e for e in evs if e["strategy"] == s and e["kind"] == "entry"]
            done = [e for e in evs if e["strategy"] == s and e["kind"] == "exit"]
            res = sum(e["pnl"] for e in done if e.get("pnl") is not None); tot += res
            opn = [e for e in self.state["swing"].values() if e["strategy"] == s] + \
                  [e for e in self.state["carry"].values() if e["strategy"] == s]
            lines = [M.tag(s), f"\U0001F4CB <b>Day over</b> - bought {len(ent)}, sold {len(done)}"
                     + (f", result {M.money(res)} (1 lot each, paper)" if done else "")]
            lines += [f"  {M.escape(M.contract(e))}: " + (M.money(e["pnl"]) if e.get("pnl") is not None else "-") for e in done]
            if opn:
                lines.append("Still open: " + ", ".join(M.escape(M.contract(e)) for e in opn))
            await self.send("\n".join(lines), chat=self.chats.get(M.group(s)))
        hit = self.state.d.get("targets_hit", {})
        for grp, ch in self.channels.items():               # channel: one short summary of every call today
            ent = [e for e in evs if e["kind"] == "entry" and M.group(e["strategy"]) == grp]
            ex = {e["id"].rsplit("|exit", 1)[0] + "|entry": e for e in evs if e["kind"] == "exit"}
            ids = {e["id"] for e in ent}
            ent += [e for k, e in self.state["swing"].items() if k not in ids and M.group(e["strategy"]) == grp]  # open swing calls
            ids = {e["id"] for e in ent}
            for k, x in ex.items():                          # swing calls bought earlier and closed today
                if k not in ids and M.group(x["strategy"]) == grp and x["time"].date() == today:
                    old = dict(x); old.update(id=k, kind="entry", ltp=x.get("entry_px"), est=x.get("entry_px"))
                    ent.append(old); self.state["entry_px"].setdefault(k, x.get("entry_px"))
            if not ent:
                await self.send(f"\U0001F4CB <b>Day summary - {today:%d %b %Y}</b>\n\nNo calls today.", chat=ch)
                continue
            rows = []
            for e in ent:
                e = dict(e); e["ltp"] = self.state["entry_px"].get(e["id"]) or e.get("ltp")
                if ex.get(e["id"]) is None and e.get("sym"):            # still open: today's price and P/L for 1 lot
                    es = self.src.symbol(e["sym"]); now = await asyncio.to_thread(self.src.ltp, es) if es else None
                    if now and (e.get("ltp") or e.get("est")):
                        e["now_px"] = now
                        e["now_pl"] = M.pnl(e.get("ltp") or e["est"], now, e["lot"], e["name"] == "SENSEX", grp.startswith("STOCK"))
                rows.append((e, ex.get(e["id"]), hit.get(e["id"], 0)))
            await self.send(M.channel_summary(today, rows), chat=ch)
        await self.send(f"\U0001F4CB <b>Day over.</b> {len(strats)} strateg{'y' if len(strats) == 1 else 'ies'} had trades; "
                        f"closed result {M.money(tot)} (1 lot each, paper). Send /report for the PDF."
                        if strats else "\U0001F4CB <b>Day over.</b> No trades today. Send /report for the PDF.")

    # -------------------------------------------------------- start
    async def post_init(self, app: Application):
        web_app = web.Application()
        web_app.router.add_get("/kite/callback", self.kite_callback)
        web_app.router.add_get("/", self.health)
        web_app.router.add_get("/api/live-calls", self.live_calls)
        from dashboard import Dashboard
        self.dash = Dashboard(self, self.cfg.get("dashboard_password", ""))
        self.dash.routes(web_app)                           # /dashboard (off unless DASHBOARD_PASSWORD is set)
        self.runner = web.AppRunner(web_app, access_log=None); await self.runner.setup()
        # only programs on this machine (Caddy, ngrok) can reach it; the internet goes through Caddy's https
        await web.TCPSite(self.runner, "127.0.0.1", self.cfg["port"]).start()
        today = now_ist().date()
        if self.state["token"] and self.state["token_day"] == today:
            if await asyncio.to_thread(self.src.use_token, self.state["token"]):
                asyncio.create_task(self.prepare_day())
        jq = app.job_queue
        jq.run_daily(self.morning, dt.time(9, 0, tzinfo=IST))
        jq.run_daily(self.end_of_day, dt.time(15, 40, tzinfo=IST))
        for hh, mm in [(h, m) for h in range(9, 16) for m in (0, 30) if dt.time(9, 30) <= dt.time(h, m) <= dt.time(15, 0)]:
            jq.run_daily(self.live_update, dt.time(hh, mm, 30, tzinfo=IST))     # channel: live prices every 30 min
        n = now_ist(); nxt = (n.replace(second=0) + dt.timedelta(minutes=5 - n.minute % 5)).replace(second=25)
        jq.run_repeating(self.scan, interval=300, first=max((nxt - n).total_seconds(), 1))
        jq.run_repeating(self.fast_watch, interval=15, first=20)
        if (nxt - n).total_seconds() > 60:
            jq.run_once(self.scan, 30)                        # catch-up check right after a restart / power cut
        await self.send("\U0001F916 Alert bot started." + ("" if self.src.logged_in else " Send /login to log in to Kite for today.")
                        + (f"\nClient execution: <b>{self.exec.shown_mode.upper()}</b>, {len(self.exec.clients)} clients"
                           + (f", {len(self.exec.problems)} problem(s) in clients.json - /clients" if self.exec.problems else "")
                           if self.exec.active else ""))

    async def post_shutdown(self, app):
        await self.runner.cleanup()

    def run(self):
        app = (Application.builder().token(self.cfg["bot_token"]).post_init(self.post_init)
               .post_shutdown(self.post_shutdown).build())
        self.app = app
        for name, fn in (("start", self.cmd_help), ("help", self.cmd_help), ("status", self.cmd_status),
                         ("today", self.cmd_today), ("pause", self.cmd_pause), ("resume", self.cmd_resume),
                         ("report", self.cmd_report), ("login", self.cmd_login), ("setup", self.cmd_setup),
                         ("clients", self.cmd_clients), ("killall", self.cmd_killall),
                         ("stopclient", self.cmd_stopclient), ("startclient", self.cmd_startclient),
                         ("enquirybot", self.cmd_enquirybot), ("loginbot", self.cmd_loginbot)):
            app.add_handler(CommandHandler(name, fn))
        app.add_handler(CallbackQueryHandler(self.on_button))
        app.add_handler(ChatMemberHandler(self.on_added, ChatMemberHandler.MY_CHAT_MEMBER))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        asyncio.set_event_loop(asyncio.new_event_loop())    # needed on Python 3.14 (server)
        app.run_polling(allowed_updates=Update.ALL_TYPES)
        logging.getLogger(__name__).info("bot stopped - exiting so the service restarts it")
        logging.shutdown()
        os._exit(0)                                         # don't hang on background Kite threads


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)       # httpx logs full URLs, which contain the bot token
    AlertBot(load_config()).run()
