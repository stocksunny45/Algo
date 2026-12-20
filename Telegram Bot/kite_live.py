"""Live market data from Zerodha Kite Connect (read-only, except place_order which is called ONLY after you tap
"Place order" and then "Yes" in Telegram, and only when ORDER_BUTTON=true)."""
import time, math, datetime as dt
from urllib.parse import quote

import pandas as pd
from kiteconnect import KiteConnect

TOKENS = dict(NIFTY=256265, SENSEX=265, VIX=264969)          # NSE:NIFTY 50, BSE:SENSEX, NSE:INDIA VIX


class KiteSource:
    def __init__(self, api_key, api_secret):
        self.kite = KiteConnect(api_key=api_key)
        self.secret = api_secret
        self.logged_in = False
        self.inst = {}            # (name, expiry, strike, kind) -> (exchange, tradingsymbol)
        self.expiries = {}        # name -> sorted option expiry dates
        self.lots = {}            # name -> lot size
        self.strikes = {}         # (name, expiry) -> sorted strikes
        self.eq_tokens = {}       # NSE stock -> instrument token
        self.nifty_fut = None     # current-month NIFTY future (token, expiry)
        self._last = 0.0

    # ---------------------------------------------------------------- login
    def login_url(self, state):
        return self.kite.login_url() + "&redirect_params=" + quote(f"state={state}", safe="")

    def create_session(self, request_token):
        data = self.kite.generate_session(request_token, api_secret=self.secret)
        self.kite.set_access_token(data["access_token"])
        self.logged_in = True
        return data["access_token"]

    def use_token(self, token):
        self.kite.set_access_token(token)
        try:
            self.kite.profile()
            self.logged_in = True
        except Exception:
            self.logged_in = False
        return self.logged_in

    # ---------------------------------------------------------------- instruments (once a day after login)
    def load_instruments(self, stock_names=()):
        self.inst.clear(); self.expiries.clear(); self.strikes.clear()
        want = set(stock_names)
        for exch in ("NFO", "BFO"):
            for r in self.kite.instruments(exch):
                n = r["name"]; seg = r["segment"]
                if seg.endswith("-OPT") and (n in ("NIFTY", "SENSEX") or n in want):
                    e = r["expiry"]
                    self.inst[(n, e, float(r["strike"]), r["instrument_type"])] = (exch, r["tradingsymbol"])
                    self.expiries.setdefault(n, set()).add(e)
                    self.strikes.setdefault((n, e), set()).add(float(r["strike"]))
                    self.lots[n] = int(r["lot_size"])
                if seg == "NFO-FUT" and n == "NIFTY":
                    if self.nifty_fut is None or r["expiry"] < self.nifty_fut[1]:
                        if r["expiry"] >= dt.date.today():
                            self.nifty_fut = (r["instrument_token"], r["expiry"])
        self.expiries = {k: sorted(v) for k, v in self.expiries.items()}
        self.strikes = {k: sorted(v) for k, v in self.strikes.items()}
        if want:
            for r in self.kite.instruments("NSE"):
                if r["tradingsymbol"] in want and r["segment"] == "NSE":
                    self.eq_tokens[r["tradingsymbol"]] = r["instrument_token"]

    def symbol(self, sym):
        """sym = dict(exch, name, expiry, strike, kind) from an event -> (exchange, tradingsymbol) or None"""
        if not sym:
            return None
        e = sym["expiry"] if isinstance(sym["expiry"], dt.date) else dt.date.fromisoformat(str(sym["expiry"])[:10])
        return self.inst.get((sym["name"], e, float(sym["strike"]), sym["kind"]))

    # ---------------------------------------------------------------- candles and prices
    def _throttle(self):
        wait = 0.36 - (time.time() - self._last)                  # Kite allows ~3 historical calls a second
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def candles(self, token, start, end, interval="5minute", oi=False):
        out = []
        a = start
        span = 1900 if interval == "day" else 90                  # Kite: 5-min max 100 days, daily max 2000 days per call
        while a <= end:
            b = min(a + dt.timedelta(days=span), end)
            self._throttle()
            out += self.kite.historical_data(token, a, b, interval, oi=oi)
            a = b + dt.timedelta(seconds=1)
        if not out:
            return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        d = pd.DataFrame(out)
        ts = pd.to_datetime(d["date"])
        if ts.dt.tz is not None:
            ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        d["ts"] = ts
        d = d.drop(columns="date")
        if interval != "day":
            d = d[(d.ts.dt.time >= dt.time(9, 15)) & (d.ts.dt.time <= dt.time(15, 25))]
        return d.reset_index(drop=True)

    def history(self, token, today, days=60):
        start = dt.datetime.combine(today - dt.timedelta(days=days), dt.time(9, 15))
        end = dt.datetime.combine(today - dt.timedelta(days=1), dt.time(15, 30))
        return self.candles(token, start, end)

    def today_bars(self, token, now):
        """completed 5-min candles of today (a candle is complete when its 5 minutes are over)"""
        d = self.candles(token, dt.datetime.combine(now.date(), dt.time(9, 15)), now)
        return d[d.ts + dt.timedelta(minutes=5) <= now].reset_index(drop=True)

    def daily(self, token, today, days=400):
        """completed DAILY candles before today: date, open, high, low, close, volume"""
        d = self.candles(token, dt.datetime.combine(today - dt.timedelta(days=days), dt.time(0, 0)),
                         dt.datetime.combine(today - dt.timedelta(days=1), dt.time(23, 59)), interval="day")
        d["date"] = d.ts.dt.date
        d = d[d.date < today]
        return d[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    def quotes(self, names):
        """today's open/high/low, last price and volume so far for NSE stocks (one call per 250 names)"""
        out = {}
        names = list(names)
        for i in range(0, len(names), 250):
            keys = [f"NSE:{n}" for n in names[i:i + 250]]
            self._throttle()
            for k, q in self.kite.quote(keys).items():
                o = q.get("ohlc") or {}
                if q.get("last_price") and o.get("open"):
                    out[k[4:]] = dict(open=float(o["open"]), high=float(o["high"]), low=float(o["low"]),
                                      close=float(q["last_price"]), volume=float(q.get("volume") or 0))
        return out

    def ltp(self, exch_sym):
        k = f"{exch_sym[0]}:{exch_sym[1]}"
        try:
            return float(self.kite.ltp([k])[k]["last_price"])
        except Exception:
            return None

    def depth(self, exch_sym):
        """best bid / ask right now (Kite quote, read-only) -> dict(bid, ask, ltp, ltt) or None"""
        k = f"{exch_sym[0]}:{exch_sym[1]}"
        try:
            q = self.kite.quote([k])[k]; d = q.get("depth") or {}
            b = [x["price"] for x in d.get("buy", []) if x.get("price")]; a = [x["price"] for x in d.get("sell", []) if x.get("price")]
            ltt = q.get("last_trade_time")
            return dict(bid=float(b[0]) if b else None, ask=float(a[0]) if a else None, ltp=q.get("last_price"),
                        ltt=ltt.isoformat() if hasattr(ltt, "isoformat") else (str(ltt) if ltt else None))
        except Exception:
            return None

    def nifty_oi_label(self, today, monthly_expiry):
        """today's NIFTY futures build-up vs yesterday (btst_oi.py logic); rollover window -> 'rollover'"""
        if self.nifty_fut is None:
            return None
        tok, exp = self.nifty_fut
        d = self.candles(tok, dt.datetime.combine(today - dt.timedelta(days=10), dt.time(9, 15)),
                         dt.datetime.combine(today, dt.time(15, 30)), interval="day", oi=True)
        if len(d) < 2:
            return None
        bdays = list(d.ts.dt.date)
        roll = False
        if monthly_expiry in bdays:
            i = bdays.index(monthly_expiry); roll = today in bdays[max(0, i - 4): i + 2]
        elif 0 <= (monthly_expiry - today).days <= 6:
            roll = True
        px = d.close.iloc[-1] / d.close.iloc[-2] - 1; oi = d.oi.iloc[-1] / max(d.oi.iloc[-2], 1) - 1
        from engine import oi_label
        return oi_label(px, oi, roll)

    # ---------------------------------------------------------------- order (only from the confirm button)
    def place_order(self, exch_sym, side, qty, product, ltp):
        tick = 0.05
        px = ltp * (1.02 if side == "BUY" else 0.98)
        px = max(round(math.floor(px / tick + 0.5) * tick, 2), tick)
        return self.kite.place_order(variety=self.kite.VARIETY_REGULAR, exchange=exch_sym[0], tradingsymbol=exch_sym[1],
                                     transaction_type=side, quantity=int(qty), product=product,
                                     order_type=self.kite.ORDER_TYPE_LIMIT, price=px, validity=self.kite.VALIDITY_DAY)
