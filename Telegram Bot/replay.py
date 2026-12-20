"""Replay mode: runs the bot's exact signal code on a past day from local data and prints the Telegram messages it
would have sent, in time order. Nothing is sent and no Kite login is needed.

usage:  python replay.py 2026-12-07 2026-12-08          (one or more days)
        python replay.py 2026-12-07 --stocks            (also the optional stock option strategies, needs local stock data)
        python replay.py 2026-12-08 --pdf               (also writes the day PDF into "Sample Reports")
        python replay.py 2026-12-08 --exec              (also shows the PAPER orders for each client in clients.json)
Data:   ..\\Supporting Files\\data_idx\\<INDEX>.csv  (read only)  +  replay_data\\<INDEX>_<day>.csv for newer days."""
import os, sys, glob, re, datetime as dt
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E          # noqa
import messages as M        # noqa
import swing_rules as SW    # noqa
from config import load_config   # noqa

SUP = os.path.join(os.path.dirname(HERE), "Supporting Files")
DAYDIR = os.path.join(os.path.dirname(HERE), "Algo", "Scripts", "Daily Data", "swroot", "data_day")   # daily stock candles


def daily_of(d5):
    """5-min candles -> daily candles (date, open, high, low, close)"""
    g = d5.groupby("day")
    return pd.DataFrame(dict(date=list(g.groups), open=g.open.first().values, high=g.high.max().values,
                             low=g.low.min().values, close=g.close.last().values))


class ReplaySwing:
    """swing strategies in replay: index daily candles from the 5-min data; stocks from the daily research files"""

    def __init__(self, day, data, vix, flags):
        self.day, self.flags, self.data = day, flags, data
        hol = data_holidays(data["NIFTY"])
        self.hol = tuple(sorted(hol))
        self.monthly = SW.rule_monthly(day - dt.timedelta(days=40), 1, hol, 6)
        self.idaily = {n: daily_of(data[n][data[n].day < day]) for n in ("NIFTY", "SENSEX")}
        vd = daily_of(vix); self.vix = dict(zip(vd.date, vd.close))
        self.mb, self.stock5 = None, {}
        if flags.get("SWING_STOCK") and os.path.isdir(DAYDIR):
            import json, stocks as S
            daily = {}
            for f in os.listdir(DAYDIR):
                n = f[:-5]
                if f.endswith(".json") and n in S.UNIVERSE["sector"]:
                    x = pd.DataFrame(json.load(open(os.path.join(DAYDIR, f), encoding="utf-8"))["data"])
                    x["date"] = pd.to_datetime(x["date"].str[:10]).dt.date
                    daily[n] = x[["date", "open", "high", "low", "close", "volume"]].astype(
                        {c: float for c in ("open", "high", "low", "close", "volume")})
            nd = self.idaily["NIFTY"].set_index("date").close
            nd.loc[day] = float(data["NIFTY"][data["NIFTY"].day == day].close.iloc[-1])
            self.today = {n: x[x.date == day] for n, x in daily.items()}
            self.mb = SW.MBContext(day, {n: x[x.date < day] for n, x in daily.items()}, nd, S.UNIVERSE["lots"],
                                   SW.rule_monthly(day - dt.timedelta(days=70), 1, hol, 6), holidays=self.hol)
            self.held = SW.mb_open_names(self.mb)
            st = S.ReplayStocks.from_local(day, {})
            self.stock5 = {n: st.full[n] for n in self.held if st is not None and n in st.full and len(st.full[n])}

    def events_until(self, now):
        ev = []
        if self.flags.get("SWING_INDEX"):
            for n in ("NIFTY", "SENSEX"):
                f = self.data[n]; b = f[(f.day == self.day) & (f.ts + dt.timedelta(minutes=5) <= now)]
                ev += SW.index_swing(n, self.idaily[n], b[["ts", "open", "high", "low", "close"]].reset_index(drop=True),
                                     self.day, self.monthly, holidays=self.hol, vix=self.vix)
        if self.mb is not None:
            intra, snap = {}, None
            for n in self.held:
                if n in self.stock5:
                    b = self.stock5[n]; intra[n] = b[b.ts + dt.timedelta(minutes=5) <= now]
                elif now.time() >= SW.T_DECIDE and len(self.today.get(n, [])):      # no 5-min data: whole day seen at 15:15
                    r = self.today[n].iloc[0]
                    intra[n] = pd.DataFrame(dict(ts=[dt.datetime.combine(self.day, dt.time(15, 10))], open=[r.open],
                                                 high=[r.high], low=[r.low], close=[r.close]))
            if now.time() >= SW.T_DECIDE:
                snap = {n: dict(open=x.open.iloc[0], high=x.high.iloc[0], low=x.low.iloc[0], close=x.close.iloc[0],
                                volume=x.volume.iloc[0]) for n, x in self.today.items() if len(x)}
                snap["__NIFTY__"] = dict(close=float(self.data["NIFTY"][self.data["NIFTY"].day == self.day].close.iloc[-1]))
                snap["__time__"] = dt.datetime.combine(self.day, SW.T_DECIDE)
            ev += SW.mb_events(self.mb, now, snap, intra)
        return ev


def load_index(n):
    parts = []
    p = os.path.join(SUP, "data_idx", f"{n}.csv")
    if os.path.exists(p):
        parts.append(pd.read_csv(p, parse_dates=["ts"]))
    for f in sorted(glob.glob(os.path.join(HERE, "replay_data", f"{n}_*.csv"))):
        parts.append(pd.read_csv(f, parse_dates=["ts"]))
    d = pd.concat(parts).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    d = d[(d.ts.dt.time >= dt.time(9, 15)) & (d.ts.dt.time <= dt.time(15, 25))]
    d["day"] = d.ts.dt.date
    return d


def index_day(n, day, data, vix, oi=None):
    d = data[n]
    today = d[d.day == day][["ts", "open", "high", "low", "close"]].reset_index(drop=True)
    hist = d[(d.day < day) & (d.day >= day - dt.timedelta(days=60))]
    atr, closes = E.daily_from_5min(hist)
    v = vix[vix.day == day].set_index("ts").close
    hol = data_holidays(d)
    return E.IndexDay(name=n, day=day, bars=today, atr=atr, prev_closes=closes, expiries=E.default_expiries(day, hol)[n],
                      vix=v, oi_label=(oi or {}).get(day), holidays=tuple(sorted(hol)),
                      hist=hist[["ts", "open", "high", "low", "close"]].reset_index(drop=True))


_HOL = {}


def data_holidays(d):
    """weekdays with no candles inside the data range = market holidays (so a holiday expiry moves to the day before)"""
    key = (len(d), d.day.iloc[-1])
    if key not in _HOL:
        have = set(d.day); x, hi, out = d.day.iloc[0], d.day.iloc[-1], set()
        while x <= hi:
            if x.weekday() < 5 and x not in have:
                out.add(x)
            x += dt.timedelta(days=1)
        _HOL[key] = out
    return _HOL[key]


ENTRIES = {}          # BUY alerts of all replayed days (swing stops on later days need them)


def say(t, text):
    print(f"\n[{t:%d %b %H:%M}] ---- Telegram message ----")
    print(re.sub(r"</?(b|i)>", "", text).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))


def steps(day):
    t = dt.datetime.combine(day, dt.time(9, 20))
    while t <= dt.datetime.combine(day, dt.time(15, 30)):
        yield t
        t += dt.timedelta(minutes=5)


def replay(day, cfg, data, vix, carry, stocks=None):
    flags = cfg["flags"]
    idx = [n for n in ("NIFTY", "SENSEX") if len(data[n][data[n].day == day])]
    if not idx:
        print(f"\n######## {day}: no local data for this day ########"); return carry
    print(f"\n################ REPLAY {day:%a %d %b %Y} ################")
    full = {n: index_day(n, day, data, vix, cfg.get("oi")) for n in idx}
    exp_today = [n for n in idx if full[n].is_expiry]
    say(dt.datetime.combine(day, dt.time(9, 0)),
        "Good morning. Tap to log in to Kite for today:\n<login link>\n"
        "Calls today: Index intraday, " + (f"Expiry ({', '.join(exp_today)})" if exp_today else "Expiry (no expiry today)")
        + ", Stock intraday, Index swing, Stock swing.")
    sent, entries, log = set(), ENTRIES, []
    swing = ReplaySwing(day, data, vix, flags) if (flags.get("SWING_INDEX") or flags.get("SWING_STOCK")) else None
    for now in steps(day):
        new = []
        for n in idx:                                       # carried BTST positions: exit at 09:20
            for pid, pos in list(carry.items()):
                if pos["name"] == n:
                    sub = full[n].bars[full[n].bars.ts + dt.timedelta(minutes=5) <= now]
                    for e in E.btst_exit(pos, E.IndexDay(**{**full[n].__dict__, "bars": sub})):
                        new.append(e); carry.pop(pid)
        for n in idx:
            sub = full[n].bars[full[n].bars.ts + dt.timedelta(minutes=5) <= now]
            dd = E.IndexDay(**{**full[n].__dict__, "bars": sub})
            new += E.all_index_events(dd, flags)
        if stocks is not None:
            new += stocks.events_until(now)
        if swing is not None:
            new += swing.events_until(now)
        for e in sorted(new, key=lambda x: x["time"]):
            if e["id"] in sent or e.get("quiet"):
                continue
            sent.add(e["id"])
            if e["kind"] == "entry":
                entries[e["id"]] = e
                if e["strategy"].startswith("BTST"):
                    carry[e["id"]] = e
            if e["kind"] == "trail":
                en = entries.get(e["id"].split("|trail|")[0] + "|entry")
                if en is not None:
                    e["opt_stop"] = M.option_at(en, e.get("stop"), en.get("est"), e["time"])
            if e["kind"] == "exit":
                en = entries.get(e["id"].replace("|exit", "|entry")) or e.get("entry_ev")
                if en is not None and en.get("est") and e.get("est"):
                    e["pnl"], e["pnl_est"] = M.pnl(en["est"], e["est"], e["lot"], e["name"] == "SENSEX", e.get("stock", False)), True
            log.append(e)
            say(now, M.fmt(e))
            if cfg.get("exec") is not None:                 # --exec: what the client accounts would do (paper)
                note = cfg["loop"].run_until_complete(cfg["exec"].handle(e, now))
                if note:
                    say(now, note)
    print(f"\n[{day:%d %b} 15:35] (end of day - send /report to get today's PDF)")
    if cfg.get("pdf") and log:
        import report_pdf
        print("PDF written:", report_pdf.build(day, log, os.path.join(HERE, "Sample Reports"), replay=True))
    return carry


def main(argv):
    days = [dt.date.fromisoformat(a) for a in argv if re.match(r"\d{4}-\d\d-\d\d$", a)]
    cfg = load_config(require_secrets=False)
    cfg["pdf"] = "--pdf" in argv
    if "--exec" in argv:                                    # paper-copy the alerts to clients.json (or the example)
        import asyncio, tempfile
        from executor import Executor
        cf = os.path.join(HERE, "clients.json")
        cf = cf if os.path.exists(cf) else os.path.join(HERE, "clients.example.json")
        cfg["exec"] = Executor(dict(cfg, exec_mode="paper", clients_file=cf, data_dir=tempfile.mkdtemp(prefix="replay_exec_")))
        cfg["loop"] = asyncio.new_event_loop()
        print(f"(client execution: PAPER, clients from {os.path.basename(cf)}, {len(cfg['exec'].clients)} clients)")
        for p in cfg["exec"].problems:
            print("  clients file problem:", p)
    if "--stocks" in argv:
        cfg["flags"]["STOCKS_BSS"] = cfg["flags"]["STOCKS_SIP"] = True
    data = {n: load_index(n) for n in ("NIFTY", "SENSEX")}
    vix = load_index("VIX")
    oi_path = os.path.join(SUP, "results", "nifty_fut_oi.csv")
    if os.path.exists(oi_path):
        o = pd.read_csv(oi_path); cfg["oi"] = {dt.date.fromisoformat(k): v for k, v in zip(o.day, o.buildup)}
    carry = {}
    for i, day in enumerate(days):
        st = None
        if cfg["flags"].get("STOCKS_BSS") or cfg["flags"].get("STOCKS_SIP"):
            import stocks as S
            st = S.ReplayStocks.from_local(day, cfg["flags"])
            if st is None:
                print(f"\n(no local stock data for {day} - stock option strategies skipped in this replay)")
        carry = replay(day, cfg, data, vix, carry, st)
        nxt = days[i + 1] if i + 1 < len(days) else None
        if carry and nxt != E.next_trading_day(day):
            nd = E.next_trading_day(day)
            if len(data["NIFTY"][data["NIFTY"].day == nd]):
                carry = replay(nd, dict(cfg, flags={k: False for k in cfg["flags"]}), data, vix, carry)
            else:
                print(f"\n(BTST position(s) open - exit would be sent at 09:20 on {nd}; no local data for that day)")


if __name__ == "__main__":
    main(sys.argv[1:])
