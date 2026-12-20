"""Multi-account execution for the intraday INDEX OPTIONS alerts:
  INDEX_INTRADAY : Trend Pullback, Trend Rider 15m  (Improved Rules 1h stays alert-only, never executed)
  EXPIRY         : Trending Expiry, Hero Zero, Gamma Blast (NIFTY / SENSEX expiry days)

Every BUY / EXIT alert of those strategies is copied to the client accounts in clients.json that are subscribed to the
strategy, each with its own number of lots. All clients' orders go out at the same time.

EXEC_MODE in .env
  off    (default) nothing happens - the bot only sends alerts, exactly as before
  paper  orders are only recorded at the option price of the alert; P&L is tracked per client; no broker is called
  live   clients whose own "mode" is "live" in clients.json get real orders through their OpenAlgo server;
         every other client stays on paper
Only strategies of the groups in EXEC_GROUPS are executed (default INDEX_INTRADAY,EXPIRY). BTST, stock and swing
alerts are never executed.

Safety
  - an entry alert older than 10 minutes (e.g. a catch-up after a restart) is not executed
  - a client whose closed P&L today reaches -max_daily_loss gets no new entries until tomorrow
  - /stopclient NAME stops new entries for one client (open trades still get their exit)
  - /killall exits every open position of every client
  - a failed live EXIT keeps the position on the list and warns you, so you can close it in the broker app
clients.json is re-read automatically when it changes (no restart needed)."""
import os, json, asyncio, logging, datetime as dt

import messages as M

log = logging.getLogger("alertbot.exec")

ENTRY_MAX_AGE = dt.timedelta(minutes=10)
MAX_LOTS = 20                     # a bigger number in clients.json is treated as a typo and refused
STRATEGY_TAG = "SunnyAlerts"      # shows in the OpenAlgo order book
DEFAULT_GROUPS = ["INDEX_INTRADAY", "EXPIRY"]
ALLOWED_GROUPS = {"INDEX_INTRADAY", "EXPIRY"}     # same-day index option trades only (MIS); nothing carried overnight
NOT_EXECUTED = {"Improved Rules 1h"}              # alert only - never copied to client accounts
_MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


# capital -> lots per trade (every strategy): a client gets the lots of the highest step its capital reaches.
# Can be changed in clients.json with "lot_table": [[100000, 2], [200000, 4], [800000, 8]]
DEFAULT_LOT_TABLE = [(100000, 2), (200000, 4), (800000, 8)]


def lots_from_capital(capital, table):
    n = 0
    for cap, lots in table:
        if capital >= cap:
            n = lots
    return min(n, MAX_LOTS)


def _lot_table(raw, problems):
    t = raw.get("lot_table") if isinstance(raw, dict) else None
    if t is None:
        return list(DEFAULT_LOT_TABLE)
    try:
        t = sorted((float(c), int(n)) for c, n in t)
        if not t or any(c <= 0 or not 1 <= n <= MAX_LOTS for c, n in t):
            raise ValueError
        if any(b[1] < a[1] for a, b in zip(t, t[1:])):
            problems.append("lot_table: more capital gives FEWER lots somewhere - check it")
        return t
    except (TypeError, ValueError):
        problems.append(f"lot_table must be [[capital, lots], ...] with lots 1..{MAX_LOTS} - using the default")
        return list(DEFAULT_LOT_TABLE)


def load_clients(path, known_strategies=None):
    """-> (clients, problems, lot_table). A client with a problem is left out, never half-loaded.
    "strategies" is either a list of strategy names (lots come from "capital" and the lot table) or
    {name: lots} to fix the lots of a strategy by hand ({name: "auto"} = from capital)."""
    if not os.path.exists(path):
        return [], [f"{os.path.basename(path)} not found"], list(DEFAULT_LOT_TABLE)
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except Exception as ex:
        return [], [f"{os.path.basename(path)} is not valid JSON: {ex}"], list(DEFAULT_LOT_TABLE)
    out, problems, seen = [], [], set()
    table = _lot_table(raw, problems)
    for i, c in enumerate(raw.get("clients", []) if isinstance(raw, dict) else []):
        name = str(c.get("name", "")).strip()
        bad = []
        if not name:
            bad.append("no name")
        elif name.lower() in seen:
            bad.append("same name twice")
        mode = str(c.get("mode", "paper")).lower()
        if mode not in ("paper", "live"):
            bad.append(f'mode must be "paper" or "live", not {mode!r}')
        strategies = {}                                  # name -> fixed lots, or None = lots from capital
        raw_s = c.get("strategies") or {}
        items = [(s, None) for s in raw_s] if isinstance(raw_s, list) else list(raw_s.items())
        for s, n in items:
            if s in NOT_EXECUTED:
                if n is None or str(n).lower() == "auto" or int(n or 0):
                    bad.append(f"{s!r} is alert-only and is never executed - remove it")
                continue
            if known_strategies is not None and s not in known_strategies:
                if s not in M.GROUP_OF:
                    bad.append(f"unknown strategy {s!r}")
                continue                                 # a real strategy whose group is not executed (EXEC_GROUPS)
            if n is None or str(n).lower() == "auto":
                strategies[s] = None; continue
            try:
                n = int(n)
            except (TypeError, ValueError):
                bad.append(f"lots for {s!r} is not a number"); continue
            if not 0 <= n <= MAX_LOTS:
                bad.append(f"lots for {s!r} must be 0..{MAX_LOTS}"); continue
            if n:
                strategies[s] = n
        try:
            capital = abs(float(c.get("capital", 0) or 0))
        except (TypeError, ValueError):
            bad.append("capital is not a number"); capital = 0
        if any(v is None for v in strategies.values()) and not capital:
            bad.append("capital is needed (lots come from capital)")
        if mode == "live" and (not c.get("host") or not c.get("apikey") or "PASTE" in str(c.get("apikey"))):
            bad.append("live mode needs host and apikey")
        try:
            max_loss = abs(float(c.get("max_daily_loss", 0) or 0))
        except (TypeError, ValueError):
            bad.append("max_daily_loss is not a number"); max_loss = 0
        if bad:
            problems.append(f"client {i + 1} ({name or '?'}): " + "; ".join(bad))
            continue
        seen.add(name.lower())
        out.append(dict(name=name, broker=str(c.get("broker", "")), mode=mode, enabled=bool(c.get("enabled", True)),
                        host=str(c.get("host", "")).rstrip("/"), apikey=str(c.get("apikey", "")),
                        product=str(c.get("product", "MIS")).upper(), max_daily_loss=max_loss, strategies=strategies,
                        capital=capital, auto_lots=lots_from_capital(capital, table),
                        employee=str(c.get("portfolio_owner") or c.get("employee") or "").strip().lower()))  # username of the portfolio owner who brought the client
    return out, problems, table


# ---------------------------------------------------------------- symbols and prices
def oa_symbol(sym):
    """event sym dict -> (OpenAlgo symbol, exchange), e.g. NIFTY30DEC2626000CE on NFO"""
    e = sym["expiry"] if isinstance(sym["expiry"], dt.date) else dt.date.fromisoformat(str(sym["expiry"])[:10])
    k = float(sym["strike"])
    ks = str(int(k)) if k.is_integer() else f"{k:g}"
    return f"{sym['name']}{e.day:02d}{_MON[e.month - 1]}{e.year % 100:02d}{ks}{sym['kind']}", sym["exch"]


def limit_price(ltp, action):
    """same rule as the Telegram order button: 2% above (BUY) / below (SELL) the price now, on the 0.05 tick"""
    tick = 0.05
    px = ltp * (1.02 if action == "BUY" else 0.98)
    return max(round(round(px / tick) * tick, 2), tick)


def _rs(x):
    return f"Rs {x:,.2f}"


# ---------------------------------------------------------------- the executor
class Executor:
    def __init__(self, cfg):
        self.mode = cfg.get("exec_mode", "off")
        self.groups = set(cfg.get("exec_groups") or DEFAULT_GROUPS) & ALLOWED_GROUPS
        self.known = {s for s, g in M.GROUP_OF.items() if g in self.groups and s not in NOT_EXECUTED}
        self.clients_path = cfg["clients_file"]
        self.path = os.path.join(cfg["data_dir"], "exec_state.json")
        self.hist_path = os.path.join(cfg["data_dir"], "exec_history.jsonl")   # every closed client trade, all days
        self._mtime = None
        self.clients, self.problems, self.lot_table = [], [], list(DEFAULT_LOT_TABLE)
        self.lock = asyncio.Lock()
        self.st = dict(day=None, pos={}, pnl={}, locked=[], stopped=[], closed=[])
        if os.path.exists(self.path):
            try:
                self.st.update(json.load(open(self.path, encoding="utf-8")))
            except Exception as ex:
                log.warning("exec state unreadable, starting fresh: %s", ex)
        self.reload(force=True)

    # -------------------------------------------------------- housekeeping
    @property
    def active(self):
        return self.mode in ("paper", "live")

    def reload(self, force=False):
        try:
            mt = os.path.getmtime(self.clients_path)
        except OSError:
            mt = None
        if force or mt != self._mtime:
            self._mtime = mt
            self.clients, self.problems, self.lot_table = load_clients(self.clients_path, self.known)
            for p in self.problems:
                log.warning("clients.json: %s", p)
            # a client without a daily loss limit (any more) is never held back by today's lock
            if self.clients:                                 # never act on a client list that failed to load
                caps = {c["name"]: c["max_daily_loss"] for c in self.clients}
                keep = [n for n in self.st.get("locked", []) if caps.get(n, 1)]   # unknown name: leave as is
                if keep != self.st.get("locked", []):
                    log.info("daily loss lock lifted for: %s", ", ".join(n for n in self.st["locked"] if n not in keep))
                    self.st["locked"] = keep
                    self.save()
            return True
        return False

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.st, f, indent=1)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def record(self, rec):
        """append a closed trade to the permanent history (client dashboards show past days and months)"""
        try:
            with open(self.hist_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(rec, day=self.st.get("day") or dt.date.today().isoformat())) + "\n")
            os.chmod(self.hist_path, 0o600)
        except OSError as ex:
            log.warning("trade history not written: %s", ex)

    def history(self):
        """all closed client trades of all days, oldest first"""
        out = []
        try:
            with open(self.hist_path, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out

    def new_day(self, day):
        d = day.isoformat()
        if self.st["day"] != d:
            self.st.update(day=d, pnl={}, locked=[], closed=[])
            self.save()

    def client_mode(self, c):
        return "live" if (self.mode == "live" and c["mode"] == "live") else "paper"

    @property
    def shown_mode(self):
        """what the messages call it: LIVE only while at least one account really trades live"""
        if self.mode != "live":
            return self.mode
        return "live" if any(c["mode"] == "live" for c in self.clients) else "paper"

    @staticmethod
    def lots_for(c, strategy):
        """fixed lots from clients.json, else the lots for the client's capital (same for every strategy)"""
        n = c["strategies"].get(strategy)
        return c["auto_lots"] if n is None else n

    def client(self, name):
        return next((c for c in self.clients if c["name"].lower() == name.lower()), None)

    # -------------------------------------------------------- broker calls (live clients only)
    async def _post(self, c, path, body):
        import aiohttp
        body = dict(body, apikey=c["apikey"])
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(c["host"] + path, json=body) as r:
                return await r.json(content_type=None)

    async def _order(self, c, action, symbol, exch, qty, ltp):
        """-> (ok, order id or reason). Never retried automatically: a retry could double an order."""
        if self.client_mode(c) == "paper":
            return True, "paper"
        if not ltp:
            return False, "no live price for the LIMIT order"
        try:
            j = await self._post(c, "/api/v1/placeorder", dict(
                strategy=STRATEGY_TAG, symbol=symbol, action=action, exchange=exch, pricetype="LIMIT",
                product=c["product"], quantity=str(qty), price=str(limit_price(ltp, action)),
                trigger_price="0", disclosed_quantity="0"))
        except Exception as ex:
            return False, f"{type(ex).__name__}: {str(ex)[:80]}"
        if isinstance(j, dict) and j.get("status") == "success":
            return True, str(j.get("orderid", "?"))
        return False, str((j or {}).get("message") if isinstance(j, dict) else j)[:120]

    # -------------------------------------------------------- alerts -> orders
    async def handle(self, e, now):
        """called by the bot for every alert; returns a Telegram note for the owner, or None"""
        if not self.active or e.get("kind") not in ("entry", "exit") or not e.get("sym") \
                or e.get("strategy") not in self.known:
            return None
        async with self.lock:
            self.reload()
            self.new_day(now.date())
            if e["kind"] == "entry":
                note = await self._entry(e, now)
            else:
                note = await self._exit(e)
            self.save()
            return note

    def _head(self, action, e, extra=""):
        tag = "LIVE" if self.shown_mode == "live" else "PAPER"
        return (f"\U0001F9FE <b>{tag} {action}</b> {M.escape(M.contract(e))}  |  {M.escape(e['strategy'])}"
                + (f"\n<i>{extra}</i>" if extra else ""))

    async def _entry(self, e, now):
        age = now - e["time"]
        subs = [c for c in self.clients if e["strategy"] in c["strategies"]]
        if not subs:
            return None
        if e["id"] in self.st["pos"]:
            return None                                     # already executed (e.g. a repeat after a restart)
        if age > ENTRY_MAX_AGE:
            return self._head("BUY", e, f"NOT executed - the alert is {int(age.total_seconds() // 60)} min old.")
        px = e.get("ltp") or e.get("est")
        symbol, exch = oa_symbol(e["sym"])
        go, lines = [], []
        for c in subs:
            why = ("switched off in clients.json" if not c["enabled"] else
                   "stopped (/startclient to resume)" if c["name"] in self.st["stopped"] else
                   "daily loss limit reached" if c["name"] in self.st["locked"] else
                   f"capital {M.money(c['capital'])} is below the lowest step of the lot table"
                   if not self.lots_for(c, e["strategy"]) else None)
            if why:
                lines.append(f"⏸ {M.escape(c['name'])}: skipped - {why}")
            else:
                go.append(c)
        if go and not px:
            return self._head("BUY", e, "NOT executed - no option price.") + "\n" + "\n".join(lines)
        results = await asyncio.gather(*[self._order(c, "BUY", symbol, exch, self.lots_for(c, e["strategy"]) * e["lot"], px)
                                         for c in go])
        held = {}
        for c, (ok, ref) in zip(go, results):
            lots = self.lots_for(c, e["strategy"]); qty = lots * e["lot"]
            who = f"{M.escape(c['name'])}" + (f" ({M.escape(c['broker'])})" if c["broker"] else "")
            if ok:
                held[c["name"]] = dict(qty=qty, lots=lots, px=px, mode=self.client_mode(c), ref=ref)
                lines.append(f"✅ {who}: {lots} lot{'s' if lots > 1 else ''} = {qty} @ {_rs(px)}"
                             + ("" if ref == "paper" else f" (order {M.escape(ref)})"))
            else:
                lines.append(f"❌ {who}: order NOT placed - {M.escape(ref)}")
        if held:
            self.st["pos"][e["id"]] = dict(contract=M.contract(e), strategy=e["strategy"], sym={
                k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in e["sym"].items()},
                bse=e["name"] == "SENSEX", clients=held, t=e["time"].strftime("%H:%M"))
        return self._head("BUY", e) + "\n" + "\n".join(lines)

    async def _exit(self, e):
        eid = e["id"][:-len("|exit")] + "|entry" if e["id"].endswith("|exit") else None
        pos = self.st["pos"].get(eid) if eid else None
        if not pos:
            return None
        px = e.get("ltp") or e.get("est")
        return await self._close(eid, pos, px, self._head("EXIT", e, M.escape(e.get("reason", ""))),
                                 e.get("reason", ""), e["time"].strftime("%H:%M"))

    async def _close(self, eid, pos, px, head, reason="", t=None):
        t = t or dt.datetime.now().strftime("%H:%M")
        symbol, exch = oa_symbol(pos["sym"])
        names = list(pos["clients"])
        by_name = {c["name"]: c for c in self.clients}
        jobs = []
        for n in names:
            h = pos["clients"][n]
            c = by_name.get(n) or dict(name=n, broker="", mode=h["mode"], host="", apikey="", product="MIS")
            if h["mode"] == "paper":
                jobs.append(asyncio.sleep(0, result=(True, "paper")))
            else:
                jobs.append(self._order(dict(c, mode="live"), "SELL", symbol, exch, h["qty"], px))
        results = await asyncio.gather(*jobs)
        lines, failed = [], {}
        for n, (ok, ref) in zip(names, results):
            h = pos["clients"][n]
            if not ok:
                failed[n] = h
                lines.append(f"⚠️ <b>{M.escape(n)}: EXIT FAILED</b> - {M.escape(ref)}. "
                             f"Close {h['qty']} {M.escape(pos['contract'])} in the broker app now.")
                continue
            pl = M.pnl(h["px"], px, h["qty"], pos.get("bse", False)) if (px and h.get("px")) else None
            day = self.st["pnl"].get(n, 0.0) + (pl or 0.0)
            self.st["pnl"][n] = day
            rec = dict(client=n, contract=pos["contract"], strategy=pos["strategy"], qty=h["qty"], mode=h["mode"],
                       t_in=pos.get("t", ""), t_out=t, buy=h.get("px"), sell=px, pnl=pl, reason=reason)
            self.st.setdefault("closed", []).append(rec)
            self.record(rec)
            lines.append(f"{'\U0001F7E2' if (pl or 0) > 0 else '\U0001F534'} {M.escape(n)}: sold {h['qty']}"
                         + (f" @ {_rs(px)}, P&L {M.money(pl)}" if pl is not None else " (no price - P&L unknown)")
                         + f"  | day {M.money(day)}")
            c = by_name.get(n)
            if c and c["max_daily_loss"] and day <= -c["max_daily_loss"] and n not in self.st["locked"]:
                self.st["locked"].append(n)
                lines.append(f"\U0001F6D1 {M.escape(n)}: daily loss limit {M.money(-c['max_daily_loss'])} reached - "
                             "no new entries today.")
        if failed:
            pos["clients"] = failed
        else:
            self.st["pos"].pop(eid, None)
        return head + "\n" + "\n".join(lines)

    # -------------------------------------------------------- commands
    async def kill_all(self, price_of):
        """exit every open position of every client. price_of(sym) -> live option price (async) or None"""
        async with self.lock:
            if not self.st["pos"]:
                return "No open positions."
            notes = []
            for eid, pos in list(self.st["pos"].items()):
                try:
                    px = await price_of(pos["sym"])
                except Exception:
                    px = None
                tag = "LIVE" if self.shown_mode == "live" else "PAPER"
                notes.append(await self._close(eid, pos, px, f"\U0001F6A8 <b>{tag} KILL ALL</b> {M.escape(pos['contract'])}"
                                                            f"  |  {M.escape(pos['strategy'])}", "kill all"))
            self.save()
            return "\n\n".join(notes)

    def set_stopped(self, name, stop):
        c = self.client(name)
        if c is None:
            return f"No client called {M.escape(name)}. Send /clients for the names."
        s = self.st["stopped"]
        if stop and c["name"] not in s:
            s.append(c["name"])
        if not stop and c["name"] in s:
            s.remove(c["name"])
        self.save()
        return (f"⏸ {M.escape(c['name'])}: no new entries until /startclient. Open trades still get their exit."
                if stop else f"▶️ {M.escape(c['name'])}: takes new entries again.")

    def overview(self):
        self.reload()
        lines = [f"<b>Execution: {self.shown_mode.upper()}</b>  (groups: {', '.join(sorted(self.groups))})"]
        if not self.clients:
            lines.append("No clients loaded - fill clients.json (see clients.example.json).")
        for c in self.clients:
            st = ("OFF in file" if not c["enabled"] else "STOPPED" if c["name"] in self.st["stopped"] else
                  "LOSS LIMIT" if c["name"] in self.st["locked"] else "on")
            strat = ", ".join(s + ("" if n is None else f" x{n}") for s, n in c["strategies"].items()) or "no strategies"
            strat = (f"capital {M.money(c['capital'])} -> {c['auto_lots']} lots: " if c["capital"] else "") + strat
            opn = sum(1 for p in self.st["pos"].values() if c["name"] in p["clients"])
            lines.append(f"\n<b>{M.escape(c['name'])}</b> {M.escape(c['broker'])} - {self.client_mode(c)}, {st}\n"
                         f"  {M.escape(strat)}\n  today {M.money(self.st['pnl'].get(c['name'], 0.0))}"
                         f", open trades {opn}"
                         + (f", loss limit {M.money(-c['max_daily_loss'])}" if c["max_daily_loss"] else ""))
        for p in self.problems:
            lines.append(f"⚠️ {M.escape(p)}")
        return "\n".join(lines)
