"""OPTIONAL stock option strategies (switch on with STOCKS_BSS / STOCKS_SIP in .env). Rules copied from the locked tests:

Best Stock Selection Stock Options (select_test.py + pullback.py, BEST = range expansion, swing-low stop, before 11:00, 1:3)
  - Stock list at each candle: top 10 up-movers by range expansion (today's range so far / 14-day ATR) -> calls,
    top 10 down-movers -> puts.
  - Pattern (5-min): >= 2 green candles, then a red candle closing below the last green body, near the day high;
    entry when a later candle (next 3) breaks the red candle's high. Stop = swing low of the move. Target 1:3.
    Entry before 11:00, time exit 15:15, max 1 call + 1 put a day. 1 strike ITM, current month (next if < 5 days).
Stocks-in-Play Momentum Stock Options (my15.py, K = orm 30, stop mid, trail, n 1, market filter, rel. volume >= 2.0)
  - At 09:45: opening-range volume >= 2x its 10-day average, strong move from the open (ATR units), right side of VWAP,
    close in the top/bottom 30% of the range; trade only in the market's direction; best score only.
  - Entry on a break of the 30-min range before 13:00 (cancelled if the other side breaks first). Stop = range middle.
    After +1R the stop trails 1R behind the best 15-min close. Exit 15:15. 1 strike ITM, current month.

Same idea as engine.py: pure functions on completed candles -> events with stable ids."""
import os, json, math, datetime as dt
import numpy as np
import pandas as pd

import engine as E

HERE = os.path.dirname(os.path.abspath(__file__))
SUP = os.path.join(os.path.dirname(HERE), "Supporting Files")
T = dt.time
UNIVERSE = json.load(open(os.path.join(HERE, "universe.json"), encoding="utf-8"))   # {"lots": {...}, "sector": {...}}

MONTHLY = [dt.date(2026, 12, 29), dt.date(2027, 1, 25), dt.date(2027, 2, 23), dt.date(2027, 3, 30)]


def strike_step(p):
    for lim, st in [(100, 1), (200, 2.5), (500, 5), (1000, 10), (2000, 20), (5000, 50), (10000, 100), (20000, 250)]:
        if p < lim:
            return st
    return 500


try:                                                            # saved real strike list (PC daily checks only; the live bot uses Kite's list)
    import sys as _sys
    _sys.path.insert(0, r"D:\Second Cluade\Sunny's Trading Research\Algo\Scripts")
    import real_strikes as _RS
except Exception:
    _RS = None


def stock_expiry(day, expiries=None):
    return next(e for e in (expiries or MONTHLY) if (e - day).days >= 5)


def est(S, K, expiry, t, sig, kind):
    return max(E.bs(S, K, E.years_to(expiry, t), sig, kind), 0.05)


class Universe:
    """today: {name: DataFrame ts,open,high,low,close,volume (completed 5-min candles)}
       hist:  {name: DataFrame of past days' 5-min candles (>= 15 trading days)}"""

    def __init__(self, day, today, hist, lots=None, expiries=None, strikes=None):
        self.day, self.today, self.lots = day, today, lots or UNIVERSE["lots"]
        self.expiries, self.strikes = expiries, strikes or {}
        self.atr, self.rv, self.pc, self.or_hist = {}, {}, {}, {}
        for n, h in hist.items():
            if h is None or not len(h):
                continue
            h = h.copy(); h["day"] = h.ts.dt.date
            d = h.groupby("day").agg(h=("high", "max"), l=("low", "min"), c=("close", "last"))
            if len(d) < 6:
                continue
            tr = pd.concat([d.h - d.l, (d.h - d.c.shift()).abs(), (d.l - d.c.shift()).abs()], axis=1).max(axis=1)
            self.atr[n] = float(tr.iloc[-14:].mean())
            lr = np.log(d.c / d.c.shift()).dropna().iloc[-20:]
            self.rv[n] = float(lr.std() * math.sqrt(252)) if len(lr) >= 5 else float("nan")
            self.pc[n] = float(d.c.iloc[-1])
            orv = h[h.ts.dt.time < T(9, 45)].groupby("day").volume.sum()       # 30-min opening-range volume per day
            self.or_hist[n] = list(orv.iloc[-10:])

    def sig(self, n):
        s = self.rv.get(n, float("nan"))
        return min(max(1.15 * s, 0.18), 0.80) if s == s else 0.30

    def strike(self, n, S0, sgn, exp=None):
        if n in self.strikes:                                   # live: real strikes from Kite's instrument list
            ks = sorted(self.strikes[n]); atm = min(ks, key=lambda k: abs(k - S0)); i = ks.index(atm) - sgn
            return ks[max(0, min(i, len(ks) - 1))]
        if _RS is not None:                                     # replay: the same rule on the saved real strike list
            k = _RS.pick(n, exp, S0, "CE" if sgn > 0 else "PE", 1, "nearest")
            if k is not None:
                return k
        st = strike_step(S0)
        return round(S0 / st) * st - sgn * st


# ---------------------------------------------------------------- Best Stock Selection (5-min pullback)
MIN_RUN, DOJI, NEAR, WAIT, TOPN = 2, 0.30, 0.10, 3, 10


def _pullback_signals(n, b):
    o, h, l, c = b.open.to_numpy(), b.high.to_numpy(), b.low.to_numpy(), b.close.to_numpy(); ts = list(b.ts)
    nb = len(c); out = []
    body, rngc = np.abs(c - o), h - l
    doji = body < DOJI * np.where(rngc > 0, rngc, 1e-9)
    col = np.where(doji, 0, np.sign(c - o))
    for kind, sgn in (("CE", 1), ("PE", -1)):
        for j in range(2, nb - 1):
            if col[j] != -sgn:
                continue
            k, run, last, first = j - 1, 0, None, None
            while k >= 0 and col[k] != -sgn:
                if col[k] == sgn:
                    run += 1; last = k if last is None else last; first = k
                k -= 1
            if run < MIN_RUN:
                continue
            if not ((kind == "CE" and c[j] < o[last]) or (kind == "PE" and c[j] > o[last])):
                continue
            hi, lo = h[:j + 1].max(), l[:j + 1].min(); dr = max(hi - lo, 1e-9)
            if kind == "CE" and hi - max(h[last:j + 1]) > NEAR * dr:
                continue
            if kind == "PE" and min(l[last:j + 1]) - lo > NEAR * dr:
                continue
            trig, stop = (h[j], l[j]) if kind == "CE" else (l[j], h[j])
            swing = l[first:j + 1].min() if kind == "CE" else h[first:j + 1].max()
            for e in range(j + 1, min(j + 1 + WAIT, nb)):
                up = h[e] > trig if kind == "CE" else l[e] < trig
                bad = l[e] < stop if kind == "CE" else h[e] > stop
                if up and bad:
                    break
                if up:
                    px = max(o[e], trig) if kind == "CE" else min(o[e], trig)
                    out.append(dict(stock=n, side=kind, j=j, e=e, entry_px=px, swing=swing, trig=trig,
                                    entry_ts=ts[e], setup_t=ts[j]))
                    break
                if bad:
                    break
    return out


def bss_events(U: Universe):
    ev, day = [], U.day
    names = [n for n, b in U.today.items() if len(b) >= 3 and n in U.pc and n in U.atr]
    if not names:
        return ev
    # per-time eligibility: pct vs previous close and range expansion so far
    C, RX = {}, {}
    for n in names:
        b = U.today[n]
        t = [x.time() for x in b.ts]
        C[n] = pd.Series(b.close.to_numpy() / U.pc[n] - 1, index=t)
        atrp = U.atr[n] / U.pc[n]
        RX[n] = pd.Series((b.high.cummax() - b.low.cummin()).to_numpy() / (atrp * b.close.to_numpy()), index=t)
    P = pd.DataFrame(C).ffill(); X = pd.DataFrame(RX).ffill()
    cache = {}

    def eligible(t):
        if t not in cache:
            p = P.loc[t].dropna(); x = X.loc[t]
            up, dn = p[p > 0].index, p[p < 0].index
            cache[t] = (set(x.reindex(up).dropna().sort_values(ascending=False).head(TOPN).index),
                        set(x.reindex(dn).dropna().sort_values(ascending=False).head(TOPN).index))
        return cache[t]

    sigs = []
    for n in names:
        for s in _pullback_signals(n, U.today[n]):
            if T(9, 20) <= s["entry_ts"].time() < T(11, 0):
                ce, pe = eligible(s["setup_t"].time())
                if s["stock"] in (ce if s["side"] == "CE" else pe):
                    sigs.append(s)
    for kind in ("CE", "PE"):
        cand = [s for s in sigs if s["side"] == kind]
        if not cand:
            continue
        first = min(s["entry_ts"] for s in cand)
        sg = max((s for s in cand if s["entry_ts"] == first), key=lambda s: abs(P.at[s["setup_t"].time(), s["stock"]]))
        ev += _bss_trade(U, sg)
    return ev


def _bss_trade(U, sg):
    n, kind = sg["stock"], sg["side"]; sgn = 1 if kind == "CE" else -1
    b = U.today[n]; o, h, l, c = b.open.to_numpy(), b.high.to_numpy(), b.low.to_numpy(), b.close.to_numpy(); ts = list(b.ts)
    e, S0, stop = sg["e"], sg["entry_px"], sg["swing"]
    risk = abs(S0 - stop)
    if risk <= 0:
        return []
    tgt = S0 + sgn * 3 * risk
    exp = stock_expiry(U.day, U.expiries); K = U.strike(n, S0, sgn, exp); lot = U.lots.get(n, 0)
    key = f"BSS|{n}|{U.day}|{kind}"; sig = U.sig(n); t0 = ts[e] + dt.timedelta(minutes=5)
    sym = dict(exch="NFO", name=n, expiry=exp, strike=K, kind=kind)
    ev = [dict(id=key + "|entry", time=t0, kind="entry", strategy="Best Stock Selection", name=n, side=kind, strike=K,
               expiry=exp, lot=lot, spot=S0, trigger=sg["trig"], stop=stop, target=tgt, est=est(S0, K, exp, ts[e], sig, kind), stock=True,
               rule=f"Stop: {n} {'below' if sgn > 0 else 'above'} {stop:,.2f} (swing). Target {tgt:,.2f} (1:3). "
                    f"Else exit 15:15.", sym=sym)]
    for j in range(e, len(c)):
        if j > e and ts[j].time() >= T(15, 15):
            xp, why, xt = o[j], "time exit 15:15", ts[j]
        else:
            worst, best = (l[j], h[j]) if kind == "CE" else (h[j], l[j])
            if sgn * (worst - stop) <= 0:
                xp, why, xt = stop, "stop", ts[j] + dt.timedelta(minutes=5)
            elif sgn * (best - tgt) >= 0:
                xp, why, xt = tgt, "target 1:3", ts[j] + dt.timedelta(minutes=5)
            else:
                continue
        ev.append(dict(id=key + "|exit", time=xt, kind="exit", strategy="Best Stock Selection", name=n, side=kind, strike=K,
                       expiry=exp, lot=lot, spot=xp, entry_spot=S0, reason=why, est=est(xp, K, exp, xt, sig, kind),
                       stock=True, sym=sym))
        break
    return ev


# ---------------------------------------------------------------- Stocks-in-Play Momentum (15-min, 30-min range)
SIP = dict(orb=2, rv_min=2.0, last_entry=T(13, 0), time_exit=T(15, 15))


def _b15(b):
    out = {}
    base = dt.datetime.combine(b.ts.iloc[0].date(), T(9, 15))
    for r in b.itertuples(index=False):
        out.setdefault(int((r.ts - base).total_seconds() // 900), []).append(r)
    res = []
    for g in sorted(out):
        s = out[g]; st = base + dt.timedelta(minutes=15 * g)
        res.append(dict(start=st, end=st + dt.timedelta(minutes=15), o=s[0].open, h=max(x.high for x in s),
                        l=min(x.low for x in s), c=s[-1].close, v=sum(x.volume for x in s), subs=s, complete=len(s) == 3))
    return res


def sip_events(U: Universe):
    rows = {}
    B = {}
    for n, b in U.today.items():
        if n not in U.atr or n not in U.pc or len(U.or_hist.get(n, [])) < 5 or not len(b):
            continue
        if b.ts.iloc[0].time() != T(9, 15):
            continue
        bb = _b15(b)
        if len(bb) < SIP["orb"] or not all(x["complete"] for x in bb[:SIP["orb"]]):
            continue
        B[n] = bb
        orb = bb[:SIP["orb"]]
        subs = [s for x in orb for s in x["subs"]]
        vol = sum(s.volume for s in subs)
        tp = sum((s.high + s.low + s.close) / 3 * s.volume for s in subs)
        orh, orl, cc, oo = max(x["h"] for x in orb), min(x["l"] for x in orb), orb[-1]["c"], orb[0]["o"]
        rvol = vol / max(np.mean(U.or_hist[n]), 1)
        rows[n] = dict(orh=orh, orl=orl, c=cc, o=oo, vwap=tp / max(vol, 1), rvol=rvol, atr=U.atr[n],
                       move=(cc - oo) / U.atr[n], pct=cc / U.pc[n] - 1,
                       pos=(cc - orl) / (orh - orl) if orh > orl else np.nan)
    if not rows:
        return []
    s = pd.DataFrame(rows).T.astype(float).replace([np.inf, -np.inf], np.nan).dropna()
    if s.empty:
        return []
    s["score"] = s.rvol * s.move.abs()
    mkt = s.pct.mean()
    t945 = dt.datetime.combine(U.day, T(9, 45))
    ev = []
    for kind in ("CE", "PE"):
        if (kind == "CE" and mkt <= 0) or (kind == "PE" and mkt >= 0):
            continue
        if kind == "CE":
            c = s[(s.rvol >= SIP["rv_min"]) & (s.move > 0) & (s.c > s.vwap) & (s.pos >= 0.7)]
        else:
            c = s[(s.rvol >= SIP["rv_min"]) & (s.move < 0) & (s.c < s.vwap) & (s.pos <= 0.3)]
        c = c.sort_values("score", ascending=False)
        if c.empty:
            ev.append(dict(id=f"SIP|{U.day}|{kind}|none", time=t945 + dt.timedelta(minutes=5), kind="info",
                           strategy="Stocks-in-Play", name="stocks",
                           text=f"No stock in play for {'calls' if kind == 'CE' else 'puts'} today (market "
                                f"{'up' if mkt > 0 else 'down'} {mkt * 100:+.2f}%)."))
            continue
        n = c.index[0]; r = c.iloc[0]
        ev += _sip_trade(U, n, kind, r, B[n])
    return ev


def _sip_trade(U, n, kind, r, bb):
    sgn = 1 if kind == "CE" else -1; key = f"SIP|{n}|{U.day}|{kind}"
    lvl = r.orh if kind == "CE" else r.orl
    stop0 = (r.orh + r.orl) / 2
    ev = [dict(id=key + "|watch", time=dt.datetime.combine(U.day, T(9, 45)), kind="watch", strategy="Stocks-in-Play",
               name=n, side=kind, lot=U.lots.get(n, 0),
               text=f"{n} is today's stock in play (rel. volume {r.rvol:.1f}x, move {r.move:+.1f} ATR). Buy a 1-strike ITM "
                    f"{kind} if {n} goes {'above' if sgn > 0 else 'below'} {lvl:,.2f} before 13:00 "
                    f"(cancelled if it first goes {'below' if sgn > 0 else 'above'} {(r.orl if sgn > 0 else r.orh):,.2f}). "
                    f"Stop {stop0:,.2f}.")]
    e = None
    for j in range(SIP["orb"], len(bb)):
        b = bb[j]
        if b["start"].time() >= SIP["last_entry"]:
            ev.append(dict(id=key + "|cancel", time=b["start"], kind="cancel", strategy="Stocks-in-Play", name=n, side=kind,
                           text=f"{n}: no break of {lvl:,.2f} before 13:00. No trade."))
            return ev
        hit = next((x for x in b["subs"] if (x.high > lvl if sgn > 0 else x.low < lvl)), None)
        if hit is not None:
            e = j; t_hit = hit.ts + dt.timedelta(minutes=5); break
        if b["complete"] and ((b["l"] < r.orl) if sgn > 0 else (b["h"] > r.orh)):
            ev.append(dict(id=key + "|cancel", time=b["end"], kind="cancel", strategy="Stocks-in-Play", name=n, side=kind,
                           text=f"{n} broke the wrong side of its 30-min range first. No trade."))
            return ev
        if not b["complete"]:
            return ev
    if e is None:
        return ev
    b = bb[e]
    S0 = max(b["o"], lvl) if sgn > 0 else min(b["o"], lvl)
    stop = stop0; risk = sgn * (S0 - stop)
    if risk <= 0:
        return ev
    exp = stock_expiry(U.day, U.expiries); K = U.strike(n, S0, sgn, exp); lot = U.lots.get(n, 0); sig = U.sig(n)
    sym = dict(exch="NFO", name=n, expiry=exp, strike=K, kind=kind)
    ev.append(dict(id=key + "|entry", time=t_hit, kind="entry", strategy="Stocks-in-Play", name=n, side=kind, strike=K,
                   expiry=exp, lot=lot, spot=S0, trigger=lvl, stop=stop, est=est(S0, K, exp, b["start"], sig, kind), stock=True,
                   rule=f"Stop: {n} {'below' if sgn > 0 else 'above'} {stop:,.2f} (range middle). After +1R ({risk:,.2f}) "
                        f"the stop trails 1R behind the best 15-min close. Exit 15:15.", sym=sym))
    best, init = S0, stop
    for j in range(e, len(bb)):
        b = bb[j]
        if j > e and b["start"].time() >= SIP["time_exit"]:
            xp, why, xt = b["o"], "time exit 15:15", b["start"]
        else:
            xp = None
            if j == e:
                if b["complete"] and sgn * ((b["l"] if sgn > 0 else b["h"]) - stop) <= 0:
                    xp, why, xt = stop, "stop", b["end"]
            else:
                for x in b["subs"]:
                    if sgn * ((x.low if sgn > 0 else x.high) - stop) <= 0:
                        xp = x.open if (x is b["subs"][0] and sgn * (x.open - stop) < 0) else stop
                        why = "stop" if stop == init else "trail stop"; xt = x.ts + dt.timedelta(minutes=5); break
            if xp is None:
                if not b["complete"]:
                    break
                best = max(best, b["c"]) if sgn > 0 else min(best, b["c"])
                if sgn * (best - S0) >= risk:
                    new = max(stop, best - risk) if sgn > 0 else min(stop, best + risk)
                    if new != stop:
                        stop = new
                        ev.append(dict(id=f"{key}|trail|{j}", time=b["end"], kind="trail", strategy="Stocks-in-Play",
                                       name=n, side=kind, strike=K, stop=stop,
                                       text=f"Move stop to {n} {stop:,.2f} (1R behind the best close {best:,.2f})."))
                continue
        ev.append(dict(id=key + "|exit", time=xt, kind="exit", strategy="Stocks-in-Play", name=n, side=kind, strike=K,
                       expiry=exp, lot=lot, spot=xp, entry_spot=S0, reason=why, est=est(xp, K, exp, xt, sig, kind),
                       stock=True, sym=sym))
        break
    return ev


def all_stock_events(U, flags):
    ev = []
    if flags.get("STOCKS_BSS"):
        ev += bss_events(U)
    if flags.get("STOCKS_SIP"):
        ev += sip_events(U)
    return ev


# ---------------------------------------------------------------- replay from the local research data (5-min, read only)
class ReplayStocks:
    def __init__(self, day, frames, flags):
        self.day, self.flags = day, flags
        self.full = {n: f[f.day == day].drop(columns="day").reset_index(drop=True) for n, f in frames.items()}
        hist = {n: f[(f.day < day) & (f.day >= day - dt.timedelta(days=45))] for n, f in frames.items()}
        self.U = Universe(day, {}, hist)

    @classmethod
    def from_local(cls, day, flags):
        D = os.path.join(SUP, "data")
        if not os.path.isdir(D):
            return None
        frames = {}
        for f in os.listdir(D):
            n = f[:-5]
            if not f.endswith(".json") or n not in UNIVERSE["sector"]:
                continue
            d = pd.DataFrame(json.load(open(os.path.join(D, f), encoding="utf-8"))["data"])
            d["ts"] = pd.to_datetime(d["date"].str[:19])
            d = d[(d.ts.dt.time >= T(9, 15)) & (d.ts.dt.time <= T(15, 25))][["ts", "open", "high", "low", "close", "volume"]]
            d["day"] = d.ts.dt.date
            frames[n] = d
        if not frames or not any(len(f[f.day == day]) for f in frames.values()):
            return None
        return cls(day, frames, flags)

    def events_until(self, now):
        self.U.today = {n: b[b.ts + dt.timedelta(minutes=5) <= now] for n, b in self.full.items()}
        return all_stock_events(self.U, self.flags)
