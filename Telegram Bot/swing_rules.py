"""Swing (multi-day) option strategies - same locked rules as the daily checks, not re-tuned.

  Swing Index Options   (sw_idx.py + sw_idx_final.py)   NIFTY + SENSEX daily candles. 9 EMA crosses the 21 EMA on the close
                        -> buy 1 lot, 1 strike in the money, monthly expiry >= 30 days away, at the NEXT day's open.
                        Exit: trailing stop 2.5 x ATR(14) behind the best close (set after each close), or at the close
                        of the 20th day / the day before expiry. One trade per index at a time.
  Momentum Burst Swing  (swing.py + swing_final.py; v2 = swing2_final.py, about Rs 25,000 a trade)  F&O stocks, daily.
                        Day move >= 2 x ATR, volume >= 2 x 20-day average, close in the top 25% of the day's range, close
                        above the 50-day average, NIFTY above its 50-day average (puts mirror it) -> buy 1 strike in the money,
                        monthly expiry >= 15 days, at the close (15:15). Stop = burst-day low (0.5-3 ATR away), target 3R,
                        time exit at the close of day 7. Max 2 new trades a day, max 5 open, one per stock.

Like engine.py these functions are PURE: they rebuild every trade from the daily candles (so a restart loses nothing)
and return only the events that happen TODAY. Today's live data = today's completed 5-min candles (+ a quote snapshot
of all stocks at 15:15 for new Momentum Burst signals)."""
import math
import datetime as dt

import numpy as np
import pandas as pd

import engine as E

T = dt.time
SWI = dict(fast=9, slow=21, trail=2.5, hold=20, min_dte=30, lookback=160)
MB = dict(g=2.0, vm=2.0, hold=7, tgt=3.0, max_pos=5, max_new=2, min_dte=15, cap=25000, lookback=60)
T_DECIDE = T(15, 15)


def monthly_expiries(expiries):
    """weekly + monthly list -> the last expiry of each month"""
    m = {}
    for e in expiries:
        m[(e.year, e.month)] = max(m.get((e.year, e.month), e), e)
    return sorted(m.values())


def rule_monthly(day, weekday=1, holidays=(), months=5):
    """last <weekday> of each month (Tuesday = NIFTY/stock rule since Sep 2025), moved back over holidays"""
    out = []
    for k in range(months):
        y, m = day.year + (day.month - 1 + k) // 12, (day.month - 1 + k) % 12 + 1
        d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
        while d.weekday() != weekday:
            d -= dt.timedelta(days=1)
        while d in holidays or d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        out.append(d)
    return out


def _end(b):
    return b.ts + dt.timedelta(minutes=5)


def _day_complete(bars):
    return len(bars) and _end(bars.iloc[-1]).time() >= T(15, 30)


def _today_row(bars):
    return dict(open=float(bars.open.iloc[0]), high=float(bars.high.max()), low=float(bars.low.min()),
                close=float(bars.close.iloc[-1]))


# ================================================================ Swing Index Options
def index_swing(name, daily, bars, day, monthly, lot=0, step=0, holidays=(), vix=None):
    """daily: DataFrame date, open, high, low, close of COMPLETED days before `day` (>= 150 rows for the EMAs).
    bars: today's completed 5-min candles. monthly: monthly expiry dates. vix: {date: close} for price estimates."""
    lot, step = lot or E.LOT[name], step or E.STEP[name]
    D = daily[daily.date < day][["date", "open", "high", "low", "close"]].reset_index(drop=True)
    has_today = len(bars) > 0
    if has_today:
        D = pd.concat([D, pd.DataFrame([dict(date=day, **_today_row(bars))])], ignore_index=True)
    N = len(D)
    if N < 60:
        return []
    tr = pd.concat([D.high - D.low, (D.high - D.close.shift()).abs(), (D.low - D.close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean().to_numpy()
    ef = D.close.ewm(span=SWI["fast"], adjust=False).mean().to_numpy()
    es = D.close.ewm(span=SWI["slow"], adjust=False).mean().to_numpy()
    dates, O, H, L, Cl = D.date.tolist(), D.open.to_numpy(), D.high.to_numpy(), D.low.to_numpy(), D.close.to_numpy()
    complete_today = has_today and _day_complete(bars)
    ev, strat, key0 = [], "Swing Index Options", f"SWI|{name}"
    vx = lambda d0: (vix or {}).get(d0, 14)

    def cross(i):
        if ef[i] > es[i] and ef[i - 1] <= es[i - 1]:
            return "CE"
        if ef[i] < es[i] and ef[i - 1] >= es[i - 1]:
            return "PE"
        return None

    def strike(spot, side):
        atm = round(spot / step) * step
        return atm - step if side == "CE" else atm + step

    def expiry_for(d0):
        return next(e for e in monthly if (e - d0).days >= SWI["min_dte"])

    t_close = dt.datetime.combine(day, T(15, 30))
    i = max(30, N - SWI["lookback"])
    while i < N:
        is_today = dates[i] == day
        if is_today and not complete_today:
            break                                            # today's signal needs today's close
        side = cross(i)
        if not side:
            i += 1; continue
        j0 = i + 1
        if j0 >= N:                                          # signal on the last known close -> buy at the next open
            if is_today:
                nd = E.next_trading_day(day, holidays); K = strike(Cl[i], side); exp = expiry_for(nd)
                ev.append(dict(id=f"{key0}|{day}|signal", time=t_close, kind="watch", strategy=strat, name=name, side=side,
                               strike=K, expiry=exp, lot=lot, swing=True,
                               text=f"{name} 9 EMA crossed {'above' if side == 'CE' else 'below'} the 21 EMA on today's close "
                                    f"({Cl[i]:,.2f}). Plan: BUY {name} {K:g} {side} ({exp:%d-%b}) at tomorrow's open, "
                                    f"{nd:%a %d %b}. I will send the BUY alert at 09:20."))
            break
        d0 = dates[j0]; spot_in = O[j0]; K = strike(spot_in, side); exp = expiry_for(d0); sgn = 1 if side == "CE" else -1
        sym = E._sym(name, exp, K, side); tid = f"{key0}|{d0}"
        entry_ev = dict(id=tid + "|entry", time=(_end(bars.iloc[0]) if d0 == day else dt.datetime.combine(d0, T(9, 20))),
                        kind="entry", strategy=strat, name=name, side=side, strike=K, expiry=exp, lot=lot, spot=spot_in,
                        stop=None, swing=True, signal_day=dates[i],
                        est=E.est_premium("calendar", spot_in, K, exp, dt.datetime.combine(d0, T(9, 20)), vx(dates[i]), side),
                        rule=f"Swing trade - hold up to {SWI['hold']} trading days. No stop today; from today's close the stop "
                             f"trails 2.5 x ATR behind the best close (I send it every evening). Time exit on day 20 or "
                             f"before expiry.", sym=sym)
        if d0 == day:
            ev.append(entry_ev)
        stop, best, j = None, spot_in, j0
        while j < N:
            dj = dates[j]; today_j = dj == day
            xp = xt = why = None
            if stop is not None:
                if today_j:
                    b0 = bars.iloc[0]
                    if sgn * (b0.open - stop) <= 0:
                        xp, xt, why = float(b0.open), _end(b0), "trail stop (opened beyond it)"
                    else:
                        for b in bars.itertuples(index=False):
                            if sgn * ((b.low if sgn > 0 else b.high) - stop) <= 0:
                                xp, xt, why = stop, b.ts + dt.timedelta(minutes=5), "2.5 ATR trail stop"; break
                elif sgn * ((L[j] if sgn > 0 else H[j]) - stop) <= 0:
                    xp, why = (min(O[j], stop) if sgn > 0 else max(O[j], stop)) if j > j0 else stop, "2.5 ATR trail stop"
            if xp is None:
                held = j - j0 + 1
                nxt = dates[j + 1] if j + 1 < N else E.next_trading_day(dj, holidays)
                due = "20-day time exit" if held >= SWI["hold"] else ("expiry near - exit" if nxt >= exp else None)
                if due:
                    if not today_j:
                        xp, why = Cl[j], due
                    else:
                        k = next((r for r in bars.itertuples(index=False) if (r.ts + dt.timedelta(minutes=5)).time() >= T(15, 20)), None)
                        if k is None:
                            break                            # sell near the close - alert at 15:20
                        xp, xt, why = float(k.close), k.ts + dt.timedelta(minutes=5), due + " (sell near the close)"
            if xp is not None:
                if today_j:
                    ev.append(dict(id=tid + "|exit", time=xt, kind="exit", strategy=strat, name=name, side=side, strike=K,
                                   expiry=exp, lot=lot, spot=xp, entry_spot=spot_in, reason=why, swing=True, entry_ev=entry_ev,
                                   est=E.est_premium("calendar", xp, K, exp, xt, vx(dates[j - 1]), side), sym=sym))
                break
            if today_j and not complete_today:
                break
            best = max(best, Cl[j]) if sgn > 0 else min(best, Cl[j])
            ns = best - sgn * SWI["trail"] * atr[j]
            new = ns if stop is None else (max(stop, ns) if sgn > 0 else min(stop, ns))
            if today_j and new != stop:
                ev.append(dict(id=f"{tid}|trail|{day}", time=t_close, kind="trail", strategy=strat, name=name, side=side,
                               strike=K, stop=new, swing=True,
                               text=f"Stop for tomorrow: {name} {'below' if sgn > 0 else 'above'} {new:,.2f} "
                                    f"(2.5 x ATR behind the best close {best:,.2f}). Day {j - j0 + 1} of {SWI['hold']}."))
            stop = new
            j += 1
        if j >= N:
            break                                            # still open
        i = max(j, j0)                                       # a new signal can come from the exit day's close
    return ev


# ================================================================ Momentum Burst Swing (stock options)
def _sstep(p):
    for lim, st in [(100, 1), (200, 2.5), (500, 5), (1000, 10), (2000, 20), (5000, 50), (10000, 100), (20000, 250)]:
        if p < lim:
            return st
    return 500


class MBContext:
    """daily panel of all stocks (completed days before `day`) + NIFTY closes. Build once a day."""

    def __init__(self, day, daily, nifty_closes, lots, expiries=None, strikes=None, holidays=(), known=None):
        self.day, self.lots, self.holidays = day, lots, holidays
        self.known = {}                           # live: BUY alerts already sent {entry day: [entry events]} - kept as is
        for e in known or []:
            self.known.setdefault(e["time"].date(), []).append(e)
        self.expiries = expiries                  # {stock: monthly expiries} (live) or a common list (replay)
        self.strikes = strikes or {}              # {(stock, expiry): [strikes]} (live)
        nd = nifty_closes[nifty_closes.index < day]
        self.dates = list(nd.index)
        f = lambda col: pd.DataFrame({n: d.set_index("date")[col] for n, d in daily.items() if len(d)}).reindex(self.dates)
        self.O, self.H, self.L, self.C, self.V = f("open"), f("high"), f("low"), f("close"), f("volume")
        self.nifty = nd.astype(float)

    def _panel(self, snap):
        """panel with today's row appended from the snapshot {stock: dict(open, high, low, close, volume)}"""
        O, H, L, C, V, nf = self.O, self.H, self.L, self.C, self.V, self.nifty
        if snap:
            r = lambda k: pd.DataFrame([{n: s[k] for n, s in snap.items() if n in C.columns}], index=[self.day])
            O, H, L, C, V = (pd.concat([X, r(k)]) for X, k in ((O, "open"), (H, "high"), (L, "low"), (C, "close"), (V, "volume")))
            nf = pd.concat([nf, pd.Series([snap["__NIFTY__"]["close"]], index=[self.day])]) if "__NIFTY__" in snap else nf
        return O, H, L, C, V, nf

    def expiry_for(self, n, d0):
        ex = self.expiries.get(n) if isinstance(self.expiries, dict) else self.expiries
        return next(e for e in ex if (e - d0).days >= MB["min_dte"])

    def strike(self, n, entry, kind, exp):
        sgn = 1 if kind == "CE" else -1; st = _sstep(entry)
        K = math.floor(entry / st) * st if sgn > 0 else math.ceil(entry / st) * st
        if K == entry:
            K -= sgn * st
        ks = self.strikes.get((n, exp))
        if ks:                                    # live: first real listed strike in the money (CE = highest below
            itm = [k for k in ks if (k < entry if sgn > 0 else k > entry)]    # the price, PE = lowest above) - same as
            K = (max(itm) if sgn > 0 else min(itm)) if itm else min(ks, key=lambda k: abs(k - K))   # the daily checks
        return K


def mb_events(ctx: MBContext, now, snap=None, intraday=None, return_open=False):
    """now: current time. snap: quote snapshot of all stocks at/after 15:15 (None before). intraday: {stock: today's
    completed 5-min candles} for the stocks held (exact stop / target times)."""
    day, intraday = ctx.day, intraday or {}
    O, H, L, C, V, nf = ctx._panel(snap if (snap and now.time() >= T_DECIDE) else None)
    dates = list(C.index); N = len(dates)
    if N < 60:
        return []
    TR = pd.concat([H - L, (H - C.shift(1)).abs(), (L - C.shift(1)).abs()]).groupby(level=0).max().reindex(dates)
    ATR = TR.rolling(14).mean(); ATRp = ATR.shift(1); AV20 = V.rolling(20).mean().shift(1); S50 = C.rolling(50).mean()
    RV = np.log(C / C.shift(1)).rolling(20).std() * math.sqrt(252)
    nup = (nf > nf.rolling(50).mean()).reindex(dates).to_numpy(); ndn = (nf < nf.rolling(50).mean()).reindex(dates).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        pos = (C - L) / (H - L).where(H > L)
        mv = (C - C.shift(1)) / ATRp
        volok = V >= MB["vm"] * AV20
        up = (mv >= MB["g"]) & volok & (pos >= 0.75) & (C > S50)
        dn = (mv <= -MB["g"]) & volok & (pos <= 0.25) & (C < S50)
    start = max(55, N - MB["lookback"])
    names = list(C.columns)
    ev, strat, open_ = [], "Momentum Burst Swing", []
    has_today = dates[-1] == day

    def sig_iv(n, i):
        rv = RV[n].iat[i - 1]
        return min(max(1.15 * (rv if rv == rv else 0.35), 0.18), 0.80)

    for i in range(start, N):
        d0 = dates[i]; is_today = d0 == day
        # ---- manage open trades on day i (entry day excluded)
        still = []
        for t in open_:
            n, sgn = t["n"], t["sgn"]; xp = xt = why = None
            if is_today:
                b = intraday.get(n)
                if b is None or not len(b):
                    still.append(t); continue
                b0 = b.iloc[0]
                if sgn * (b0.open - t["stop"]) <= 0:
                    xp, xt, why = float(b0.open), _end(b0), "stop (opened beyond it)"
                elif sgn * (b0.open - t["tgt"]) >= 0:
                    xp, xt, why = float(b0.open), _end(b0), "target (opened beyond it)"
                else:
                    for r in b.itertuples(index=False):
                        if sgn * ((r.low if sgn > 0 else r.high) - t["stop"]) <= 0:
                            xp, xt, why = t["stop"], r.ts + dt.timedelta(minutes=5), "stop"; break
                        if sgn * ((r.high if sgn > 0 else r.low) - t["tgt"]) >= 0:
                            xp, xt, why = t["tgt"], r.ts + dt.timedelta(minutes=5), "target 3R"; break
                if xp is None:
                    held = i - t["i"] + 1; nxt = E.next_trading_day(day, ctx.holidays)
                    due = "7-day time exit" if held >= MB["hold"] else ("expiry near - exit" if nxt >= t["exp"] else None)
                    if due:
                        k = next((r for r in b.itertuples(index=False) if (r.ts + dt.timedelta(minutes=5)).time() >= T_DECIDE), None)
                        if k is not None:
                            xp, xt, why = float(k.close), k.ts + dt.timedelta(minutes=5), due + " (sell near the close)"
            else:
                o, h, l, c = O[n].iat[i], H[n].iat[i], L[n].iat[i], C[n].iat[i]
                if c != c:
                    still.append(t); continue
                if sgn * (o - t["stop"]) <= 0:
                    xp, why = o, "stop"
                elif sgn * (o - t["tgt"]) >= 0:
                    xp, why = o, "target"
                elif sgn * ((l if sgn > 0 else h) - t["stop"]) <= 0:
                    xp, why = t["stop"], "stop"
                elif sgn * ((h if sgn > 0 else l) - t["tgt"]) >= 0:
                    xp, why = t["tgt"], "target"
                else:
                    nxt = dates[i + 1] if i + 1 < N else E.next_trading_day(d0, ctx.holidays)
                    if i - t["i"] + 1 >= MB["hold"] or nxt >= t["exp"]:
                        xp, why = c, "time"
            if xp is not None:
                t["exit_i"] = i
                if is_today:
                    ev.append(dict(id=t["id"] + "|exit", time=xt, kind="exit", strategy=strat, name=n, side=t["kind"],
                                   strike=t["K"], expiry=t["exp"], lot=t["lot"], spot=xp, entry_spot=t["entry"], reason=why,
                                   stock=True, swing=True, entry_ev=t["ev"], sym=t["ev"]["sym"],
                                   est=max(E.bs(xp, t["K"], E.years_to(t["exp"], xt), t["iv"], t["kind"]), 0.05)))
            still.append(t)                                  # exit day still counts as a busy slot (backtest rule)
        busy = [t for t in still if t.get("exit_i", i) >= i]
        open_ = [t for t in still if "exit_i" not in t]
        # ---- new signals on day i close (today: only from the 15:15 snapshot)
        if is_today and not (snap and now.time() >= T_DECIDE):
            continue
        cand = []
        for n in names:
            u, dd = bool(up[n].iat[i]), bool(dn[n].iat[i])
            if not (u or dd):
                continue
            if (u and not nup[i]) or (dd and not ndn[i]):
                continue
            c, l, h = C[n].iat[i], L[n].iat[i], H[n].iat[i]
            sc = abs(mv[n].iat[i]) * V[n].iat[i] / AV20[n].iat[i]
            cand.append((sc, n, "CE" if u else "PE", c, l if u else h))
        held_names = {t["n"] for t in busy}; slots = len(busy); new = 0
        if not is_today and d0 in ctx.known:              # the bot already sent these BUYs: keep exactly those trades
            for e in ctx.known[d0]:
                n, sgn = e["name"], (1 if e["side"] == "CE" else -1)
                exp = e["expiry"] if isinstance(e["expiry"], dt.date) else dt.date.fromisoformat(str(e["expiry"])[:10])
                risk = sgn * (e["spot"] - e["stop"])
                t = dict(id=e["id"].rsplit("|", 1)[0], n=n, i=i, sgn=sgn, kind=e["side"], entry=e["spot"], stop=e["stop"],
                         tgt=e["spot"] + sgn * MB["tgt"] * risk, K=e["strike"], exp=exp, lot=e["lot"],
                         iv=sig_iv(n, i) if n in RV else 0.3, ev=e)
                open_.append(t); busy.append(t)
            continue
        for sc, n, kind, entry, stop in sorted(cand, key=lambda x: -x[0]):
            if slots >= MB["max_pos"] or new >= MB["max_new"]:
                break
            if n in held_names or n not in ctx.lots:
                continue
            sgn = 1 if kind == "CE" else -1; a = ATR[n].iat[i]
            risk = sgn * (entry - stop)
            if risk < 0.5 * a:
                stop = entry - sgn * 0.5 * a; risk = 0.5 * a
            if risk > 3 * a:
                continue
            try:
                exp = ctx.expiry_for(n, d0)
            except StopIteration:
                continue
            K = ctx.strike(n, entry, kind, exp); iv = sig_iv(n, i); lot = int(ctx.lots[n])
            tin = dt.datetime.combine(d0, T_DECIDE)
            ep = max(E.bs(entry, K, E.years_to(exp, tin), iv, kind), 0.05)
            one = ep * lot
            v2 = (f"v2 (about Rs 25,000 a trade): {max(1, int(MB['cap'] // one))} lot(s)" if one <= 2 * MB["cap"]
                  else "v2: skip (one lot costs more than Rs 50,000)")
            tid = f"MB|{n}|{d0}"; tgt = entry + sgn * MB["tgt"] * risk
            e = dict(id=tid + "|entry", time=(snap.get("__time__", tin) if is_today else tin), kind="entry", strategy=strat,
                     name=n, side=kind, strike=K, expiry=exp, lot=lot, spot=entry, stop=stop, target=tgt, stock=True,
                     swing=True, est=ep,
                     text=f"{n} moved {mv[n].iat[i]:+.1f} x ATR today on {V[n].iat[i] / AV20[n].iat[i]:.1f} x average volume, "
                          f"closing at {pos[n].iat[i] * 100:.0f}% of the day's range. {v2}.",
                     rule=f"Buy near the close (15:15-15:25). Stop: {n} {'below' if sgn > 0 else 'above'} {stop:,.2f}. "
                          f"Target: {tgt:,.2f} (3R). Else sell at the close of day {MB['hold']}.",
                     sym=dict(exch="NFO", name=n, expiry=exp, strike=K, kind=kind))
            if is_today:
                ev.append(e)
            t = dict(id=tid, n=n, i=i, sgn=sgn, kind=kind, entry=entry, stop=stop, tgt=tgt, K=K, exp=exp, lot=lot, iv=iv, ev=e)
            open_.append(t); busy.append(t); held_names.add(n); slots += 1; new += 1
    return open_ if return_open else ev


def mb_open_names(ctx: MBContext):
    """stocks with a Momentum Burst trade still open after yesterday's close (fetch their 5-min candles today)"""
    return sorted(t["n"] for t in mb_events(ctx, dt.datetime.combine(ctx.day, T(9, 0)), return_open=True))