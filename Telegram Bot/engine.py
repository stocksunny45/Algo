"""Signal engine for the index option strategies (copied from the locked backtest rules, not re-tuned).

Every function here is PURE: it gets today's completed 5-minute candles (and a little history) and returns the list of
events (watch / entry / stop moved / exit / info) that are known at that moment. The live bot and the replay mode both
call the same functions, so what you see in replay is exactly what the bot would have sent.

Source of each rule (Supporting Files):
  Trend Pullback Index Options  idx.py + idx_final.py  (pullback, orm 15, avg trend, bar stop, narrow 0.5, cutoff 13:00,
                                                        trail 1R, max risk 0.6 ATR, 1 trade per index per day, 15-min)
  Trending Expiry               expiry.py  trend T=12:00 m=0.5 trail=0.35 ATR   (expiry day only)
  Hero Zero                     expiry.py  hero  E=14:00 k=0.2 ATR, exit 15:20   (expiry day only)
  BTST CE and PE buying         btst.py + reports_btst_cepe.py (CE: 0.5 ATR, top 30%; PE: 0.8 ATR, bottom 30%, below 20-day
                                average, optional NIFTY futures OI long-unwinding skip), 4 strikes ITM, buy 15:20, sell 09:20
"""
import math
import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.stats import norm

LOT = dict(NIFTY=65, SENSEX=20)
STEP = dict(NIFTY=50, SENSEX=100)
R_ = 0.065
T = dt.time


# ---------------------------------------------------------------- small helpers
def bs(S, K, Ty, sig, kind):
    Ty = max(Ty, 1e-6)
    d1 = (math.log(S / K) + (R_ + 0.5 * sig * sig) * Ty) / (sig * math.sqrt(Ty)); d2 = d1 - sig * math.sqrt(Ty)
    if kind == "CE":
        return S * norm.cdf(d1) - K * math.exp(-R_ * Ty) * norm.cdf(d2)
    return K * math.exp(-R_ * Ty) * norm.cdf(-d2) - S * norm.cdf(-d1)


def years_to(expiry, t):
    return max((dt.datetime.combine(expiry, T(15, 30)) - t).total_seconds(), 60) / (365 * 24 * 3600)


def trade_years(expiry, t):
    """BTST model: trading minutes left (375 a day) / (252 x 375)"""
    m = max((15 * 60 + 30) - (t.hour * 60 + t.minute), 0)
    d, n = t.date() + dt.timedelta(days=1), 0
    while d <= expiry:
        n += d.weekday() < 5; d += dt.timedelta(days=1)
    return max(m + n * 375, 1) / (252 * 375)


def est_premium(model, S, K, expiry, t, vix, kind):
    """model estimate of the option price - used only when there is no live quote (replay mode)"""
    base = max(vix or 14, 8) / 100
    if model == "calendar":
        return max(bs(S, K, years_to(expiry, t), base, kind), 0.05)
    if model == "expiry":                                   # same-day expiry, with the backtest's small smile
        Ty = years_to(expiry, t)
        z = abs(math.log(K / S)) / (base * math.sqrt(max(Ty, 1e-6)))
        return max(bs(S, K, Ty, base * (1 + 0.1 * min(z, 4)), kind), 0.05)
    return max(bs(S, K, trade_years(expiry, t), base, kind), 0.05)   # "trading"


def _pm(exp, d):
    """price model: same-day expiry option -> expiry-day model, else calendar"""
    return "expiry" if exp == d.day else "calendar"


def weekday_expiries(start, end, weekday, holidays=()):
    out, d = [], start
    while d <= end:
        if d.weekday() == weekday:
            e = d
            while e in holidays or e.weekday() >= 5:
                e -= dt.timedelta(days=1)
            out.append(e)
        d += dt.timedelta(days=1)
    return out


def default_expiries(today, holidays=()):
    """rule-based weekly expiries (NIFTY Tuesday, SENSEX Thursday). The live bot uses Kite's instrument list instead."""
    a, b = today - dt.timedelta(days=7), today + dt.timedelta(days=70)
    return dict(NIFTY=weekday_expiries(a, b, 1, holidays), SENSEX=weekday_expiries(a, b, 3, holidays))


def next_trading_day(day, holidays=()):
    d = day + dt.timedelta(days=1)
    while d.weekday() >= 5 or d in holidays:
        d += dt.timedelta(days=1)
    return d


def hm(t):
    return t.strftime("%H:%M")


# ---------------------------------------------------------------- per-index context
@dataclass
class IndexDay:
    name: str
    day: dt.date
    bars: pd.DataFrame            # today's COMPLETED 5-min candles: ts (candle start, IST, naive), open, high, low, close
    atr: float                    # 14-day ATR of the days before today
    prev_closes: list             # daily closes before today (oldest first), at least 19 for the BTST put check
    expiries: list                # sorted option expiry dates for this index
    vix: pd.Series = None         # India VIX 5-min closes by candle start (only for replay price estimates)
    lot: int = 0
    step: int = 0
    oi_label: str = None          # NIFTY futures OI build-up label for today (BTST put OI check), None = unknown
    holidays: tuple = ()
    hist: pd.DataFrame = None     # 5-min candles of PAST days (about 60 days) - needed by Trend Rider 15m / Improved Rules 1h (9/20 EMA)

    def __post_init__(self):
        self.lot = self.lot or LOT[self.name]
        self.step = self.step or STEP[self.name]

    @property
    def is_expiry(self):
        return self.day in set(self.expiries)

    def expiry_after(self, d):
        return next(e for e in self.expiries if e > d)

    def current_expiry(self, d):
        """present week's expiry: today's if today is expiry day, else the next one (Trend Pullback + Trend Rider 15m + Improved Rules 1h)"""
        return next(e for e in self.expiries if e >= d)

    def vix_at(self, ts):
        if self.vix is None or not len(self.vix):
            return None
        s = self.vix[self.vix.index <= ts]
        return float(s.iloc[-1]) if len(s) else float(self.vix.iloc[0])


def daily_from_5min(hist):
    """hist: 5-min candles of PAST days (ts, open, high, low, close). -> (atr14, list of daily closes)"""
    h = hist.copy(); h["day"] = h.ts.dt.date
    d = h.groupby("day").agg(h=("high", "max"), l=("low", "min"), c=("close", "last"))
    tr = pd.concat([d.h - d.l, (d.h - d.c.shift()).abs(), (d.l - d.c.shift()).abs()], axis=1).max(axis=1)
    atr = float(tr.iloc[-14:].mean()) if len(tr) >= 15 else float("nan")
    return atr, list(d.c)


def _ev(**kw):
    return kw


# ---------------------------------------------------------------- 1. Trend Pullback (15-min candles)
TP = dict(orm=15, narrow=0.5, cutoff=T(13, 0), start=T(10, 15), maxrisk=0.6, minrisk=0.08, time_exit=T(15, 15))


def _bars15(b5, day):
    """group 5-min candles into 15-min candles (9:15, 9:30, ...). Returns list of dicts; 'subs' = 5-min rows inside."""
    out = {}
    base = dt.datetime.combine(day, T(9, 15))
    for r in b5.itertuples(index=False):
        g = int((r.ts - base).total_seconds() // 900)
        out.setdefault(g, []).append(r)
    res = []
    for g in sorted(out):
        s = out[g]
        st = base + dt.timedelta(minutes=15 * g)
        res.append(dict(start=st, end=st + dt.timedelta(minutes=15), o=s[0].open, h=max(x.high for x in s),
                        l=min(x.low for x in s), c=s[-1].close, subs=s, complete=len(s) == 3))
    return res


def trend_pullback(d: IndexDay):
    n, ev = d.name, []
    key = f"TP|{n}|{d.day}"
    B = _bars15(d.bars, d.day)
    if not B or not B[0]["complete"] or not d.atr == d.atr:
        return ev
    orh, orl = B[0]["h"], B[0]["l"]
    lim = TP["narrow"] * d.atr
    if orh - orl > lim:
        ev.append(_ev(id=key + "|skip", time=B[0]["end"], kind="info", strategy="Trend Pullback", name=n,
                      text=f"{n}: first 15-min candle range {orh - orl:,.0f} pts is wider than the limit {lim:,.0f} "
                           f"(0.5 x ATR). No Trend Pullback trade on {n} today."))
        return ev
    C = [b for b in B if b["complete"]]
    tp = np.array([(b["h"] + b["l"] + b["c"]) / 3 for b in C])
    avg = np.cumsum(tp) / np.arange(1, len(tp) + 1)

    # setups (candle k touches the day-average line and closes back in the trend direction)
    setups = []
    for k in range(1, len(C)):
        te = C[k]["end"].time()
        if te > TP["cutoff"]:
            break
        if te < TP["start"] or k < 3:
            continue
        c, band = C[k]["c"], 0.0005 * C[k]["c"]
        up = c > avg[k] and avg[k] > avg[k - 3] and C[k]["l"] <= avg[k] + band and c > C[k]["o"]
        dn = c < avg[k] and avg[k] < avg[k - 3] and C[k]["h"] >= avg[k] - band and c < C[k]["o"]
        if up or dn:
            side = "CE" if up else "PE"
            setups.append(dict(k=k, side=side, trig=C[k]["h"] if up else C[k]["l"], stop=C[k]["l"] if up else C[k]["h"],
                               t=C[k]["end"], avg=avg[k]))

    for s in setups:                      # watch alert as soon as the setup candle closes
        sgn = 1 if s["side"] == "CE" else -1
        risk = sgn * (s["trig"] - s["stop"])
        win_end = s["t"] + dt.timedelta(minutes=45)
        if win_end.time() > TP["cutoff"]:
            win_end = dt.datetime.combine(d.day, TP["cutoff"])
        s["win_end"] = win_end
        s["too_wide"] = risk > TP["maxrisk"] * d.atr

    # walk the 5-min candles in time order: triggers, then the trade
    if not setups:
        return ev
    trade = None
    pending = []
    si = 0
    for bi, b in enumerate(B):
        # add setups whose candle has closed before this 15-min candle starts
        while si < len(setups) and setups[si]["t"] <= b["start"]:
            pending.append(setups[si]); si += 1
        j = bi
        if trade is None:
            for x5 in b["subs"]:
                if trade is not None:
                    break
                for s in list(pending):
                    if not (s["k"] < j <= s["k"] + 3) or b["end"].time() > TP["cutoff"]:
                        continue
                    hit = x5.high > s["trig"] if s["side"] == "CE" else x5.low < s["trig"]
                    if not hit:
                        continue
                    sgn = 1 if s["side"] == "CE" else -1
                    px = max(s["trig"], b["o"]) if sgn > 0 else min(s["trig"], b["o"])
                    stop = s["stop"]; risk = sgn * (px - stop)
                    if risk < TP["minrisk"] * d.atr:
                        stop = px - sgn * TP["minrisk"] * d.atr; risk = TP["minrisk"] * d.atr
                    pending.remove(s)
                    tnow = x5.ts + dt.timedelta(minutes=5)
                    if risk > TP["maxrisk"] * d.atr:
                        ev.append(_ev(id=f"{key}|wide|{s['k']}", time=tnow, kind="info", strategy="Trend Pullback", name=n,
                                      text=f"{n} {s['side']} setup triggered but the stop is too far ({risk:,.0f} pts > "
                                           f"0.6 x ATR = {TP['maxrisk'] * d.atr:,.0f}). Skipped."))
                        continue
                    K = (math.floor(px / d.step) * d.step if sgn > 0 else math.ceil(px / d.step) * d.step)
                    if K == px:
                        K -= sgn * d.step
                    exp = d.current_expiry(d.day)
                    trade = dict(j=j, side=s["side"], sgn=sgn, entry=px, stop=stop, cur=stop, best=px, risk=risk, K=K,
                                 exp=exp, t=tnow)
                    ev.append(_ev(id=key + "|entry", time=tnow, kind="entry", strategy="Trend Pullback", name=n,
                                  side=s["side"], strike=K, expiry=exp, lot=d.lot, spot=px, stop=stop, trigger=s["trig"],
                                  est=est_premium(_pm(exp, d), px, K, exp, tnow, d.vix_at(x5.ts), s["side"]),
                                  rule=f"Stop: {n} {'below' if sgn > 0 else 'above'} {stop:,.2f}. After a +1R move "
                                       f"({risk:,.0f} pts) the stop trails 1R behind the best 15-min close. Else exit 15:15.",
                                  sym=dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=exp, strike=K, kind=s["side"])))
                    break
            if trade is not None:
                pending = []
                continue
            # expire setups whose window is over
            for s in list(pending):
                if j >= s["k"] + 3 and b["complete"] or b["end"].time() > TP["cutoff"]:
                    pending.remove(s)
                    ev.append(_ev(id=f"{key}|cancel|{s['k']}", time=min(b["end"], s["win_end"]), kind="cancel",
                                  strategy="Trend Pullback", name=n, side=s["side"],
                                  text=f"{n} {s['side']} watch cancelled - price did not break {s['trig']:,.2f} in time."))
            continue
        # ---- manage the open trade (15-min logic; touches are checked on each 5-min candle for faster alerts)
        if j <= trade["j"]:
            continue
        sgn, cur = trade["sgn"], trade["cur"]
        xp = why = xt = None
        if sgn * (b["o"] - cur) <= 0:
            xp, why, xt = b["o"], "stop", b["subs"][0].ts + dt.timedelta(minutes=5)
        else:
            for x5 in b["subs"]:
                if sgn * ((x5.low if sgn > 0 else x5.high) - cur) <= 0:
                    xp, why, xt = cur, ("trail stop" if cur != trade["stop"] else "stop"), x5.ts + dt.timedelta(minutes=5)
                    break
        if xp is None and b["complete"] and b["end"].time() >= TP["time_exit"]:
            xp, why, xt = b["c"], "time exit 15:15", b["end"]
        if xp is not None:
            ev.append(_ev(id=key + "|exit", time=xt, kind="exit", strategy="Trend Pullback", name=n, side=trade["side"],
                          strike=trade["K"], expiry=trade["exp"], lot=d.lot, spot=xp, entry_spot=trade["entry"], reason=why,
                          est=est_premium(_pm(trade["exp"], d), xp, trade["K"], trade["exp"], xt, d.vix_at(xt - dt.timedelta(minutes=5)),
                                          trade["side"]),
                          sym=dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=trade["exp"], strike=trade["K"],
                                   kind=trade["side"])))
            break
        if b["complete"]:
            c = b["c"]
            trade["best"] = max(trade["best"], c) if sgn > 0 else min(trade["best"], c)
            if sgn * (trade["best"] - trade["entry"]) >= trade["risk"]:
                cand = trade["best"] - sgn * trade["risk"]
                new = max(cur, cand) if sgn > 0 else min(cur, cand)
                if new != cur:
                    trade["cur"] = new
                    ev.append(_ev(id=f"{key}|trail|{j}", time=b["end"], kind="trail", strategy="Trend Pullback", name=n,
                                  side=trade["side"], strike=trade["K"], stop=new,
                                  text=f"Move stop to {n} {new:,.2f} (1R behind the best close {trade['best']:,.2f})."))
    # setups that are still waiting -> watch alerts (sent once)
    for s in setups:
        if trade is not None and s["t"] >= trade["t"] - dt.timedelta(minutes=5):
            continue                      # one trade per index per day: no new watch once the trade is on
        if s["too_wide"]:
            continue
        sgn = 1 if s["side"] == "CE" else -1
        K = (math.floor(s["trig"] / d.step) * d.step if sgn > 0 else math.ceil(s["trig"] / d.step) * d.step)
        if K == s["trig"]:
            K -= sgn * d.step
        stp = s["stop"]
        if sgn * (s["trig"] - stp) < TP["minrisk"] * d.atr:
            stp = s["trig"] - sgn * TP["minrisk"] * d.atr
        ev.append(_ev(id=f"{key}|watch|{s['k']}", time=s["t"], kind="watch", strategy="Trend Pullback", name=n,
                      side=s["side"], strike=K, expiry=d.current_expiry(d.day), lot=d.lot, trigger=s["trig"], stop=stp,
                      until=s["win_end"],
                      text=f"Buy {n} {K:g} {s['side']} if {n} goes {'above' if sgn > 0 else 'below'} {s['trig']:,.2f} "
                           f"before {hm(s['win_end'])}. Stop {stp:,.2f}."))
    return ev


# ---------------------------------------------------------------- 2. Trending Expiry  3. Hero Zero  (5-min, expiry day)
EXP_TREND = dict(T="12:00", m=0.5, trail=0.35)
HERO = dict(E="14:00", k=0.2)


def _k_end_at(b5, hhmm):
    """index of the first 5-min candle whose END time is >= hh:mm (same as expiry.bar_at on candle end times)"""
    tt = T(*map(int, hhmm.split(":")))
    for i, ts in enumerate(b5.ts):
        if (ts + dt.timedelta(minutes=5)).time() >= tt:
            return i
    return None


def trending_expiry(d: IndexDay):
    ev, n = [], d.name
    if not d.is_expiry or not len(d.bars) or d.atr != d.atr:
        return ev
    b = d.bars.reset_index(drop=True); key = f"ET|{n}|{d.day}"
    kT = _k_end_at(b, EXP_TREND["T"])
    if kT is None:
        return ev
    o, h, l, c = b.open.to_numpy(), b.high.to_numpy(), b.low.to_numpy(), b.close.to_numpy()
    avg = np.cumsum((h + l + c) / 3) / np.arange(1, len(c) + 1)
    end = lambda i: b.ts[i] + dt.timedelta(minutes=5)
    mv = c[kT] - o[0]
    if abs(mv) < EXP_TREND["m"] * d.atr or (mv > 0 and c[kT] < avg[kT]) or (mv < 0 and c[kT] > avg[kT]):
        ev.append(_ev(id=key + "|none", time=end(kT), kind="info", strategy="Trending Expiry", name=n,
                      text=f"{n} expiry: move from open at 12:00 = {mv:+,.0f} pts (needed {EXP_TREND['m'] * d.atr:,.0f} "
                           f"on the trend side of the day average). No Trending Expiry trade."))
        return ev
    up = mv > 0; S = c[kT]; kind = "CE" if up else "PE"; st = d.step
    K = (math.floor(S / st) * st - (st if S % st == 0 else 0)) if up else (math.ceil(S / st) * st + (st if S % st == 0 else 0))
    sgn = 1 if up else -1; trail = EXP_TREND["trail"] * d.atr; best = S; stop = S - sgn * trail
    sym = dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=d.day, strike=K, kind=kind)
    ev.append(_ev(id=key + "|entry", time=end(kT), kind="entry", strategy="Trending Expiry", name=n, side=kind, strike=K,
                  expiry=d.day, lot=d.lot, spot=S, stop=stop,
                  est=est_premium("expiry", S, K, d.day, end(kT), d.vix_at(b.ts[kT]), kind),
                  rule=f"Stop: {n} {'below' if up else 'above'} {stop:,.2f}, trailing {trail:,.0f} pts (0.35 ATR) behind the "
                       f"best 5-min close. Else exit 15:15.", sym=sym))
    k_out = _k_end_at(b, "15:15")
    last = len(c) - 1 if k_out is None else min(k_out, len(c) - 1)
    for k in range(kT + 1, last + 1):
        if sgn * ((l[k] if up else h[k]) - stop) <= 0:
            ev.append(_ev(id=key + "|exit", time=end(k), kind="exit", strategy="Trending Expiry", name=n, side=kind, strike=K,
                          expiry=d.day, lot=d.lot, spot=stop, entry_spot=S, reason="trail stop",
                          est=est_premium("expiry", stop, K, d.day, end(k), d.vix_at(b.ts[k]), kind), sym=sym))
            return ev
        best = max(best, c[k]) if up else min(best, c[k])
        new = max(stop, best - trail) if up else min(stop, best + trail)
        stop = new
        if k == k_out:
            ev.append(_ev(id=key + "|exit", time=end(k), kind="exit", strategy="Trending Expiry", name=n, side=kind, strike=K,
                          expiry=d.day, lot=d.lot, spot=c[k], entry_spot=S, reason="time exit 15:15",
                          est=est_premium("expiry", c[k], K, d.day, end(k), d.vix_at(b.ts[k]), kind), sym=sym))
            return ev
    if stop != S - sgn * trail:
        ev.append(_ev(id=f"{key}|trail|{last}", time=end(last), kind="trail", strategy="Trending Expiry", name=n, side=kind,
                      strike=K, stop=stop, quiet=True, text=f"Trailing stop now {n} {stop:,.2f}."))
    return ev


def hero_zero(d: IndexDay):
    ev, n = [], d.name
    if not d.is_expiry or not len(d.bars) or d.atr != d.atr:
        return ev
    b = d.bars.reset_index(drop=True); key = f"HZ|{n}|{d.day}"
    kE = _k_end_at(b, HERO["E"])
    if kE is None or kE == 0:
        return ev
    o, h, l, c = b.open.to_numpy(), b.high.to_numpy(), b.low.to_numpy(), b.close.to_numpy()
    end = lambda i: b.ts[i] + dt.timedelta(minutes=5)
    k_end = _k_end_at(b, "15:20")
    hi, lo = h[:kE].max(), l[:kE].min()
    last = len(c) - 1 if k_end is None else k_end - 1
    for k in range(kE, last + 1):
        if h[k] > hi or l[k] < lo:
            up = h[k] > hi and not (l[k] < lo and c[k] < o[k])
            S = c[k]; dist = HERO["k"] * d.atr; st = d.step
            K = (math.ceil((S + dist) / st) * st) if up else (math.floor((S - dist) / st) * st)
            kind = "CE" if up else "PE"
            sym = dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=d.day, strike=K, kind=kind)
            ev.append(_ev(id=key + "|entry", time=end(k), kind="entry", strategy="Hero Zero", name=n, side=kind, strike=K,
                          expiry=d.day, lot=d.lot, spot=S, stop=None,
                          est=est_premium("expiry", S, K, d.day, end(k), d.vix_at(b.ts[k]), kind),
                          rule=f"{n} broke the day's {'high ' + format(hi, ',.2f') if up else 'low ' + format(lo, ',.2f')} after 14:00. "
                               f"No stop - the whole premium is the risk. Exit at 15:20.", sym=sym))
            if k_end is not None and k_end < len(c):
                ev.append(_ev(id=key + "|exit", time=end(k_end), kind="exit", strategy="Hero Zero", name=n, side=kind, strike=K,
                              expiry=d.day, lot=d.lot, spot=c[k_end], entry_spot=S, reason="time exit 15:20",
                              est=est_premium("expiry", c[k_end], K, d.day, end(k_end), d.vix_at(b.ts[k_end]), kind), sym=sym))
            return ev
    if k_end is not None and k_end < len(c):
        ev.append(_ev(id=key + "|none", time=end(k_end), kind="info", strategy="Hero Zero", name=n,
                      text=f"{n} expiry: no break of the day's high {hi:,.2f} / low {lo:,.2f} after 14:00. No Hero Zero trade."))
    return ev


# ---------------------------------------------------------------- 4. BTST CE and PE buying (decide 15:20, sell 09:20 next day)
BTST = dict(ce_m=0.5, pe_m=0.8, itm=4)


def btst_entry(d: IndexDay, ce=True, pe=True, pe_oi_check=False):
    ev, n = [], d.name
    if not len(d.bars) or d.atr != d.atr:
        return ev
    b = d.bars.reset_index(drop=True); key = f"BT|{n}|{d.day}"
    k = _k_end_at(b, "15:20")
    if k is None or (b.ts[k] + dt.timedelta(minutes=5)).time() != T(15, 20):
        return ev
    hi, lo = b.high[:k + 1].max(), b.low[:k + 1].min(); c = b.close[k]; o0 = b.open[0]
    pos = (c - lo) / (hi - lo) if hi > lo else 0.5
    trv = (c - o0) / d.atr
    closes = list(d.prev_closes[-19:]) + [c]
    up20 = c > float(np.mean(closes)) if len(closes) >= 20 else None
    t0 = b.ts[k] + dt.timedelta(minutes=5)
    side = None
    why = (f"{n} at 15:20: {c - o0:+,.0f} pts from the open ({trv:+.2f} ATR), close at {pos * 100:.0f}% of the day's range"
           + ("" if up20 is None else f", {'above' if up20 else 'below'} the 20-day average {np.mean(closes):,.0f}"))
    if ce and trv >= BTST["ce_m"] and pos >= 0.7:
        side = "CE"
    elif pe and trv <= -BTST["pe_m"] and pos <= 0.3 and up20 is False:
        if pe_oi_check and d.oi_label == "long unwinding":
            ev.append(_ev(id=key + "|none", time=t0, kind="info", strategy="BTST", name=n,
                          text=why + ". Put signal, but NIFTY futures show long unwinding - skipped (OI check)."))
            return ev
        side = "PE"
    if side is None:
        ev.append(_ev(id=key + "|none", time=t0, kind="info", strategy="BTST", name=n, text=why + ". No BTST trade."))
        return ev
    exit_day = next_trading_day(d.day, d.holidays)
    exp = next(e for e in d.expiries if e > exit_day)
    atm = round(c / d.step) * d.step
    K = atm - BTST["itm"] * d.step if side == "CE" else atm + BTST["itm"] * d.step
    sym = dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=exp, strike=K, kind=side)
    ev.append(_ev(id=key + "|entry", time=t0, kind="entry", strategy="BTST " + side, name=n, side=side, strike=K, expiry=exp,
                  lot=d.lot, spot=c, stop=None, exit_day=exit_day, text=why + ".",
                  est=est_premium("trading", c, K, exp, t0, d.vix_at(b.ts[k]), side),
                  rule=f"Buy now (15:20-15:25), 4 strikes in the money. No stop, no target. "
                       f"SELL at 09:20 on {exit_day:%a %d %b}.", sym=sym))
    return ev


def btst_exit(pos, d: IndexDay):
    """pos = the saved BTST entry event; d = the exit day's IndexDay. Exit = close of the 09:15-09:20 candle."""
    b = d.bars.reset_index(drop=True)
    k = _k_end_at(b, "09:20")
    if k is None:
        return []
    S1 = b.close[k]; t1 = b.ts[k] + dt.timedelta(minutes=5)
    exp = pos["expiry"] if isinstance(pos["expiry"], dt.date) else dt.date.fromisoformat(str(pos["expiry"]))
    return [_ev(id=pos["id"].replace("|entry", "|exit"), time=t1, kind="exit", strategy=pos["strategy"], name=pos["name"],
                side=pos["side"], strike=pos["strike"], expiry=exp, lot=pos["lot"], spot=S1, entry_spot=pos["spot"],
                reason="09:20 next-day exit", est=est_premium("trading", S1, pos["strike"], exp, t1, d.vix_at(b.ts[k]), pos["side"]),
                sym=pos.get("sym"))]


def oi_label(px_chg, oi_chg, rollover):
    """NIFTY futures build-up label, same as btst_oi.py"""
    if rollover or oi_chg is None or px_chg is None:
        return "rollover"
    if px_chg >= 0:
        return "long build-up" if oi_chg > 0 else "short covering"
    return "short build-up" if oi_chg > 0 else "long unwinding"


def _sym(n, exp, K, kind):
    return dict(exch="NFO" if n == "NIFTY" else "BFO", name=n, expiry=exp, strike=K, kind=kind)


# ---------------------------------------------------------------- 5. Gamma Blast (expiry day, 15-min, Final Rules v2)
GB = dict(width=1.0, buf=0.001, range_end=T(12, 0), last_start=T(14, 15), time_exit=T(15, 15))


def gamma_blast(d: IndexDay):
    """morning range 9:15-12:00; first 15-min CLOSE beyond it (+-0.1%) between 12:00 and 14:30 in the direction of
    yesterday's close -> buy the ATM option; exit on a 15-min close back past the range middle, else 15:15."""
    ev, n = [], d.name
    if not d.is_expiry or not len(d.bars) or not d.prev_closes:
        return ev
    key = f"GB|{n}|{d.day}"
    B = _bars15(d.bars, d.day)
    rng = [b for b in B if b["start"].time() < GB["range_end"]]
    if len(rng) < 11 or not rng[-1]["complete"]:
        return ev
    hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
    mid, w, pc = (hi + lo) / 2, (hi - lo) / lo * 100, float(d.prev_closes[-1])
    t12 = dt.datetime.combine(d.day, GB["range_end"])
    up_lvl, dn_lvl = hi * (1 + GB["buf"]), lo * (1 - GB["buf"])
    if w > GB["width"]:
        ev.append(_ev(id=key + "|none", time=t12, kind="info", strategy="Gamma Blast", name=n,
                      text=f"{n} expiry: morning range {lo:,.2f} - {hi:,.2f} is {w:.2f}% wide (limit 1.0%). No Gamma Blast trade."))
        return ev
    ev.append(_ev(id=key + "|watch", time=t12, kind="watch", strategy="Gamma Blast", name=n, lot=d.lot,
                  text=f"{n} morning range {lo:,.2f} - {hi:,.2f} ({w:.2f}%). CALL if a 15-min candle CLOSES above "
                       f"{up_lvl:,.2f} (and above yesterday's {pc:,.2f}); PUT if it closes below {dn_lvl:,.2f} (and below "
                       f"yesterday's close). Watching until 14:30."))
    hit = None
    for i, b in enumerate(B):
        if not (GB["range_end"] <= b["start"].time() <= GB["last_start"]) or not b["complete"]:
            continue
        if b["c"] > up_lvl:
            hit = (i, "CE"); break
        if b["c"] < dn_lvl:
            hit = (i, "PE"); break
    if hit is None:
        if any(b["complete"] and b["start"].time() == GB["last_start"] for b in B):
            ev.append(_ev(id=key + "|none", time=dt.datetime.combine(d.day, T(14, 30)), kind="info", strategy="Gamma Blast",
                          name=n, text=f"{n} expiry: no 15-min close beyond {up_lvl:,.2f} / {dn_lvl:,.2f} by 14:30. No Gamma Blast trade."))
        return ev
    i, kind = hit; b = B[i]; c = b["c"]; up = kind == "CE"
    if (up and c <= pc) or (not up and c >= pc):
        ev.append(_ev(id=key + "|none", time=b["end"], kind="info", strategy="Gamma Blast", name=n,
                      text=f"{n} broke the morning range at {hm(b['end'])} ({'up' if up else 'down'}, close {c:,.2f}) but is on the "
                           f"wrong side of yesterday's close {pc:,.2f}. No Gamma Blast trade."))
        return ev
    K = round(c / d.step) * d.step; sym = _sym(n, d.day, K, kind)
    ev.append(_ev(id=key + "|entry", time=b["end"], kind="entry", strategy="Gamma Blast", name=n, side=kind, strike=K,
                  expiry=d.day, lot=d.lot, spot=c, stop=mid,
                  est=est_premium("expiry", c, K, d.day, b["end"], d.vix_at(b["end"] - dt.timedelta(minutes=5)), kind),
                  rule=f"Stop: a 15-min candle closing {'below' if up else 'above'} the range middle {mid:,.2f}. Else exit 15:15.",
                  sym=sym))
    for b2 in B[i + 1:]:
        if b2["end"].time() > GB["time_exit"] or not b2["complete"]:
            break
        why = None
        if (up and b2["c"] < mid) or (not up and b2["c"] > mid):
            why = "stop: close past range middle"
        elif b2["end"].time() == GB["time_exit"]:
            why = "time exit 15:15"
        if why:
            ev.append(_ev(id=key + "|exit", time=b2["end"], kind="exit", strategy="Gamma Blast", name=n, side=kind, strike=K,
                          expiry=d.day, lot=d.lot, spot=b2["c"], entry_spot=c, reason=why,
                          est=est_premium("expiry", b2["c"], K, d.day, b2["end"], d.vix_at(b2["end"] - dt.timedelta(minutes=5)), kind),
                          sym=sym))
            break
    return ev


# ---------------------------------------------------------------- 6. Trend Rider 15m (was Improved Rules 15 min) + Improved Rules 1h, 1R trailing stop
IMP = dict(min_range=0.0012, buy_end=T(14, 0), sell_from=T(11, 0), sell_to=T(14, 0), time_exit=T(15, 15))


def _tf_bars(b5, tf, today):
    """5-min candles of one or more days -> tf-minute candles per day, starting 9:15 (last one ends 15:30)"""
    out = []
    for day, g in b5.groupby(b5.ts.dt.date, sort=True):
        base = dt.datetime.combine(day, T(9, 15)); close = dt.datetime.combine(day, T(15, 30))
        grp = {}
        for r in g.itertuples(index=False):
            grp.setdefault(int((r.ts - base).total_seconds() // (tf * 60)), []).append(r)
        for k in sorted(grp):
            s = grp[k]; st = base + dt.timedelta(minutes=tf * k); en = min(st + dt.timedelta(minutes=tf), close)
            need = int((en - st).total_seconds() // 300)
            out.append(dict(day=day, start=st, end=en, o=s[0].open, h=max(x.high for x in s), l=min(x.low for x in s),
                            c=s[-1].close, subs=s, complete=(day < today) or len(s) >= need))
    return out


def improved(d: IndexDay, tf=15):
    """alert candle after a same-day 9/20 EMA cross (green, low touches 9 EMA, low above 20 EMA, range >= 0.12%);
    entry when the NEXT candle breaks its high (puts mirror it, 11:00-14:00 only); stop = alert candle low;
    1R trailing stop once the trade is +1R on a candle close; exit 15:15. One trade at a time per index."""
    ev, n = [], d.name
    if d.hist is None or not len(d.bars):
        return ev
    strat = "Trend Rider 15m" if tf == 15 else "Improved Rules 1h"; key = f"IM{tf}|{n}|{d.day}"
    cols = ["ts", "open", "high", "low", "close"]
    allb = pd.concat([d.hist[cols], d.bars[cols]], ignore_index=True)
    B = _tf_bars(allb, tf, d.day)
    C = [b for b in B if b["complete"]]
    cl = pd.Series([b["c"] for b in C], dtype=float)
    E9, E20 = cl.ewm(span=9, adjust=False).mean().to_numpy(), cl.ewm(span=20, adjust=False).mean().to_numpy()
    TB = [b for b in B if b["day"] == d.day]
    first = next((i for i, b in enumerate(C) if b["day"] == d.day), None)
    if first is None:
        return ev
    sigs, bon, son = [], False, False
    for i in range(1, len(C)):
        b = C[i]
        if b["day"] != C[i - 1]["day"]:
            bon = son = False
        if E9[i - 1] <= E20[i - 1] and E9[i] > E20[i]:
            bon, son = True, False
        if E9[i - 1] >= E20[i - 1] and E9[i] < E20[i]:
            son, bon = True, False
        if bon and (b["c"] < E20[i] or E9[i] < E20[i]):
            bon = False
        if son and (b["c"] > E20[i] or E9[i] > E20[i]):
            son = False
        if i < first:
            continue
        big = (b["h"] - b["l"]) >= IMP["min_range"] * b["c"]; ct = b["end"].time()
        if bon and big and b["c"] > b["o"] and b["l"] <= E9[i] and b["c"] > E9[i] and b["l"] > E20[i] and ct <= IMP["buy_end"]:
            sigs.append((i - first, 1))
        if son and big and b["c"] < b["o"] and b["h"] >= E9[i] and b["c"] < E9[i] and b["h"] < E20[i] \
                and IMP["sell_from"] <= ct <= IMP["sell_to"]:
            sigs.append((i - first, -1))
    busy = -1
    for a, s in sigs:
        if a <= busy:
            continue
        A = TB[a]; kind = "CE" if s > 0 else "PE"
        trig, sl = (A["h"], A["l"]) if s > 0 else (A["l"], A["h"])
        e = a + 1
        nxt_start = A["end"]
        if nxt_start.time() >= IMP["time_exit"]:
            continue
        K = (math.floor((trig - 1e-9) / d.step) * d.step) if s > 0 else (math.ceil((trig + 1e-9) / d.step) * d.step)
        exp = d.current_expiry(d.day)
        ev.append(_ev(id=f"{key}|watch|{hm(A['start'])}", time=A["end"], kind="watch", strategy=strat, name=n, side=kind,
                      strike=K, expiry=exp, lot=d.lot, trigger=trig, stop=sl,
                      text=f"Buy {n} {K:g} {kind} if {n} goes {'above' if s > 0 else 'below'} {trig:,.2f} during the next "
                           f"{tf}-min candle ({hm(nxt_start)}-{hm(min(nxt_start + dt.timedelta(minutes=tf), dt.datetime.combine(d.day, T(15, 30))))}). "
                           f"Stop {sl:,.2f}."))
        if e >= len(TB):
            break                                            # next candle not started yet - still watching
        Bq = TB[e]
        hit = next((x for x in Bq["subs"] if (x.high > trig if s > 0 else x.low < trig)), None)
        if hit is None:
            if Bq["complete"]:
                ev.append(_ev(id=f"{key}|cancel|{hm(A['start'])}", time=Bq["end"], kind="cancel", strategy=strat, name=n,
                              side=kind, text=f"{n} {kind} watch cancelled - the next candle did not break {trig:,.2f}."))
                continue
            break
        entry = max(Bq["o"], trig) if s > 0 else min(Bq["o"], trig)
        R = abs(entry - sl); tin = hit.ts + dt.timedelta(minutes=5)
        K = (math.floor((entry - 1e-9) / d.step) * d.step) if s > 0 else (math.ceil((entry + 1e-9) / d.step) * d.step)
        sym = _sym(n, exp, K, kind)
        ev.append(_ev(id=f"{key}|{hm(A['start'])}|entry", time=tin, kind="entry", strategy=strat, name=n, side=kind, strike=K,
                      expiry=exp, lot=d.lot, spot=entry, stop=sl, trigger=trig,
                      est=est_premium(_pm(exp, d), entry, K, exp, tin, d.vix_at(hit.ts), kind),
                      rule=f"Stop: {n} {'below' if s > 0 else 'above'} {sl:,.2f}. After a +1R move ({R:,.0f} pts, on a {tf}-min "
                           f"close) the stop trails 1R behind the best close. Else exit 15:15.", sym=sym))
        stop, best, on, j, done = sl, entry, False, e, False
        xid = f"{key}|{hm(A['start'])}|exit"
        mk = lambda px, t, why: _ev(id=xid, time=t, kind="exit", strategy=strat, name=n, side=kind, strike=K, expiry=exp,
                                    lot=d.lot, spot=px, entry_spot=entry, reason=why, sym=sym,
                                    est=est_premium(_pm(exp, d), px, K, exp, t, d.vix_at(t - dt.timedelta(minutes=5)), kind))
        while j < len(TB):
            b = TB[j]
            why = "trail stop" if on and (stop - sl) * s > 0 else "stop"
            if j > e:
                if s * (b["o"] - stop) <= 0:
                    ev.append(mk(b["o"], b["subs"][0].ts + dt.timedelta(minutes=5), why)); done = True
                else:
                    x = next((x for x in b["subs"] if s * ((x.low if s > 0 else x.high) - stop) <= 0), None)
                    if x is not None:
                        ev.append(mk(stop, x.ts + dt.timedelta(minutes=5), why)); done = True
            elif b["complete"] and s * (b["c"] - stop) <= 0:
                ev.append(mk(stop, b["end"], why)); done = True
            if done or not b["complete"]:
                break
            best = max(best, b["c"]) if s > 0 else min(best, b["c"])
            if not on and s * (best - entry) >= R:
                on = True
            if on:
                new = max(stop, best - R) if s > 0 else min(stop, best + R)
                if new != stop:
                    stop = new
                    ev.append(_ev(id=f"{key}|{hm(A['start'])}|trail|{hm(b['start'])}", time=b["end"], kind="trail",
                                  strategy=strat, name=n, side=kind, strike=K, stop=stop,
                                  text=f"Move stop to {n} {stop:,.2f} (1R behind the best close {best:,.2f})."))
            if b["end"].time() >= IMP["time_exit"]:
                ev.append(mk(b["c"], b["end"], "time exit 15:15")); done = True
                break
            j += 1
        if not done:
            break                                            # trade still open: no new signal until it is closed
        busy = j
    return ev


def all_index_events(d: IndexDay, flags):
    ev = []
    if flags.get("TREND_PULLBACK", True):
        ev += trend_pullback(d)
    if flags.get("IMPROVED_15M", True):
        ev += improved(d, 15)
    if flags.get("IMPROVED_1H", True):
        ev += improved(d, 60)
    if flags.get("TRENDING_EXPIRY", True):
        ev += trending_expiry(d)
    if flags.get("HERO_ZERO", True):
        ev += hero_zero(d)
    if flags.get("GAMMA_BLAST", True):
        ev += gamma_blast(d)
    if flags.get("BTST_CE", True) or flags.get("BTST_PE", True):
        ev += btst_entry(d, flags.get("BTST_CE", True), flags.get("BTST_PE", True), flags.get("BTST_PE_OI_CHECK", False))
    return ev
