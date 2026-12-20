"""Turns engine events into short Telegram messages (HTML). One message per alert; every message starts with its
group and strategy name, so the calls of each strategy stay separate (and each group can go to its own chat)."""
import datetime as dt
from html import escape as _esc


def escape(s):
    return _esc(str(s), quote=False)


ICON = dict(watch="\U0001F440", entry="\U0001F7E2", exit="\U0001F534", trail="\U0001F6E1", cancel="⚪", info="ℹ️")
SIDE = dict(CE="CALL (CE)", PE="PUT (PE)")

# every strategy belongs to one group; each group can be sent to its own Telegram chat (see .env.example)
GROUP_OF = {"Trend Pullback": "INDEX_INTRADAY", "Trend Rider 15m": "INDEX_INTRADAY", "Improved Rules 1h": "INDEX_INTRADAY",
            "BTST": "INDEX_BTST", "BTST CE": "INDEX_BTST", "BTST PE": "INDEX_BTST",
            "Trending Expiry": "EXPIRY", "Hero Zero": "EXPIRY", "Gamma Blast": "EXPIRY",
            "Best Stock Selection": "STOCK_INTRADAY", "Stocks-in-Play": "STOCK_INTRADAY",
            "Swing Index Options": "INDEX_SWING", "Momentum Burst Swing": "STOCK_SWING"}
GROUPS = ["INDEX_INTRADAY", "EXPIRY", "INDEX_BTST", "STOCK_INTRADAY", "INDEX_SWING", "STOCK_SWING"]
GROUP_LABEL = dict(INDEX_INTRADAY="\U0001F4C8 INDEX OPTIONS INTRADAY", INDEX_BTST="\U0001F319 INDEX BTST (overnight)",
                   EXPIRY="⚡ NIFTY / SENSEX EXPIRY", STOCK_INTRADAY="\U0001F3E2 STOCK OPTIONS INTRADAY",
                   INDEX_SWING="\U0001F4C5 INDEX OPTIONS SWING", STOCK_SWING="\U0001F4C5 STOCK OPTIONS SWING")


def group(strategy):
    return GROUP_OF.get(strategy, "INDEX_INTRADAY")


def tag(strategy):
    return f"<b>{GROUP_LABEL[group(strategy)]}  |  {escape(strategy)}</b>"


def _exp(e):
    if e is None:
        return ""
    if isinstance(e, str):
        e = dt.date.fromisoformat(e[:10])
    return e.strftime("%d-%b")


def contract(e):
    return f"{e['name']} {e['strike']:g} {e['side']} {_exp(e.get('expiry'))}"


def money(x):
    return ("-Rs " if x < 0 else "Rs ") + f"{abs(x):,.0f}"


def price_line(e):
    if e.get("ltp") is not None:
        return f"Option price now: <b>Rs {e['ltp']:,.2f}</b> (live)"
    if e.get("est") is not None:
        return f"Option price: about Rs {e['est']:,.2f} (estimate)"
    return ""


def _d(x):
    return x if isinstance(x, dt.date) else dt.date.fromisoformat(str(x)[:10])


def _iv(px, S, K, Ty, kind):
    """volatility that gives the model entry price (so the stop/target prices use the same option model)"""
    import engine as E
    lo, hi = 0.01, 4.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if E.bs(S, K, Ty, mid, kind) < px:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def option_at(entry, level, base=None, t=None):
    """about what the option will cost when the index / stock is at `level` (at time t, default: entry time).
    base = the live option price at entry (the model move is added to it)."""
    import engine as E
    est0 = entry.get("est")
    if not est0 or level is None:
        return None
    exp, t0 = _d(entry["expiry"]), entry["time"]
    iv = _iv(est0, entry["spot"], entry["strike"], E.years_to(exp, t0), entry["side"])
    p = E.bs(level, entry["strike"], E.years_to(exp, t or t0), iv, entry["side"])
    b = base if base else est0
    return max(b + (p - est0), 0.05)


def option_line(e):
    """BUY at about Rs X | SL Rs Y | Target Rs Z  (option premium levels)"""
    px = e.get("ltp") if e.get("ltp") is not None else e.get("est")
    if not px:
        return ""
    parts = [f"\U0001F449 <b>Option: BUY at about Rs {px:,.2f}</b>"]
    sl = option_at(e, e.get("stop"), px)
    if sl is not None:
        parts.append(f"<b>SL Rs {sl:,.2f}</b>")
    elif e["strategy"] == "Swing Index Options":
        parts.append("SL: sent tonight after the close")
    else:
        parts.append("no SL - the premium paid is the risk")
    tg = option_at(e, e.get("target"), px)
    if tg is not None:
        parts.append(f"<b>Target Rs {tg:,.2f}</b>")
    elif e.get("stop") is not None:
        parts.append("no fixed target (trailing stop / time exit)")
    return "  |  ".join(parts)


FEE_X = 3.0                                    # "clears fees" = gain to target >= 3x the round-trip cost of 1 lot
CHOP_FROM, CHOP_TO = dt.time(11, 30), dt.time(13, 30)
CHOP_STRATEGIES = {"Trend Pullback", "Best Stock Selection", "Stocks-in-Play"}   # midday was worse in their backtests


def fee_line(e):
    """round-trip cost of 1 lot (brokerage 2 x Rs 20, STT, exchange, GST, SEBI, stamp) and the target cushion"""
    px = e.get("ltp") if e.get("ltp") is not None else e.get("est")
    qty = e.get("lot") or 0
    if not px or not qty:
        return ""
    tg = option_at(e, e.get("target"), px)
    sell = (tg if tg is not None else px) * qty
    if e.get("stock") or group(e["strategy"]).startswith("STOCK"):
        cost = stock_opt_costs(px * qty, sell)
    else:
        cost = opt_costs(px * qty, sell, 0.000325 if e.get("name") == "SENSEX" else 0.0003503)
    if tg is None:
        return f"Fees for 1 lot (buy + sell): about Rs {cost:,.0f}  |  no fixed target, so no fee cushion"
    gain = (tg - px) * qty
    x = gain / cost if cost else 0
    verdict = "clears fees" if gain >= FEE_X * cost else "does NOT clear 3x fees"
    return f"Fees for 1 lot (buy + sell): about Rs {cost:,.0f}  |  target worth Rs {gain:,.0f} = {x:.1f}x fees - {verdict}"


def chop_line(e):
    if e.get("swing") or e["strategy"] not in CHOP_STRATEGIES:
        return ""
    t = e["time"].time()
    return "⚠️ <b>Midday chop (11:30-13:30) - low quality</b>" if CHOP_FROM <= t < CHOP_TO else ""


def channel_fmt(e):
    """short call for a channel: contract, buy, stoploss, target - nothing else. None = not sent to the channel."""
    k = e["kind"]
    px = e.get("ltp") if e.get("ltp") is not None else e.get("est")
    if k == "entry":
        if not px:
            return None
        sl, tg = option_at(e, e.get("stop"), px), option_at(e, e.get("target"), px)
        lines = [f"\U0001F7E2 <b>BUY {escape(contract(e))}</b>",
                 f"Buy at: <b>Rs {px:,.2f}</b>",
                 "Stoploss: " + (f"<b>Rs {sl:,.2f}</b>" if sl is not None else "-")]
        if tg is not None:
            lines.append(f"Target: <b>Rs {tg:,.2f}</b>")
        elif sl is not None and px > sl:                   # trailing trades: targets every 1R (= the first risk)
            r = px - sl
            lines.append("Targets: " + "  |  ".join(f"T{i} <b>Rs {px + i * r:,.2f}</b>" for i in (1, 2, 3)) + "  (trailing)")
        else:
            lines.append("Target: trailing SL")
        return "\n".join(lines)
    if k == "exit":
        line = f"\U0001F534 <b>EXIT {escape(contract(e))}</b>" + (f" at <b>Rs {px:,.2f}</b>" if px else "")
        pl = e.get("pnl")
        if pl is not None:                                 # always show the result, profit or loss
            line += (f"\n✅ Profit for 1 lot: <b>{money(pl)}</b>" if pl > 0
                     else f"\n❌ Loss for 1 lot: <b>{money(pl)}</b>")
        return line
    if k == "trail":
        name = escape(contract(e)) if e.get("expiry") else f"{escape(e['name'])} {e['strike']:g} {e['side']}"
        if not e.get("opt_stop"):                          # no option estimate: give the index level instead
            below = "below" if e["side"] == "CE" else "above"
            return f"\U0001F501 <b>{name}</b>: trail stoploss - exit if {escape(e['name'])} goes {below} <b>{e['stop']:,.2f}</b>"
        sl, ent = e["opt_stop"], e.get("opt_entry")
        note = ""                                         # stoploss premium + rupees locked for 1 lot
        if ent and e.get("lot"):
            pl = pnl(ent, sl, e["lot"], e["name"] == "SENSEX", group(e.get("strategy", "")).startswith("STOCK"))
            note = (f"\n\U0001F512 Profit locked for 1 lot: <b>{money(pl)}</b>" if pl > 0
                    else "\n\U0001F512 SL at cost - no loss now" if abs(sl - ent) <= 0.01 * ent
                    else f"\n\U0001F6E1 Max loss for 1 lot now: <b>{money(pl)}</b>")
        if e.get("target_no") and ent and e.get("opt_r"):
            n = e["target_no"]
            return (f"\U0001F3AF <b>{name}: Target {n} reached</b> (Rs {ent + n * e['opt_r']:,.2f})\n"
                    f"Trail stoploss to <b>Rs {sl:,.2f}</b> (premium){note}")
        if e.get("near"):
            return (f"\U0001F501 <b>{name}: near Target {e['near']}</b>\n"
                    f"Trail stoploss to <b>Rs {sl:,.2f}</b> (Target {e['near'] - 1} price){note}")
        return f"\U0001F501 <b>{name}</b>: trail stoploss to <b>Rs {sl:,.2f}</b>{note}"
    return None


EXIT_WHY = {"stop": "SL hit", "trail stop": "trail SL", "time exit 15:15": "3:15 PM exit"}


def channel_summary(day, rows):
    """rows = [(entry, exit or None, targets reached)] -> one short day-end message for a channel"""
    lines = [f"\U0001F4CB <b>Day summary - {day:%d %b %Y}</b>", ""]
    wins = losses = 0
    for i, (en, ex, tgt) in enumerate(rows, 1):
        buy = en.get("ltp") if en.get("ltp") is not None else en.get("est")
        head = f"{i}. <b>{escape(contract(en))}</b>"
        if ex is None:
            since = f" (since {en['time']:%d %b})" if en["time"].date() != day else ""
            if buy and en.get("now_px"):
                word = "\U0001F7E2 Profit" if en["now_pl"] > 0 else "\U0001F534 Loss"
                lines.append(f"{head}{since}\n   Buy {buy:,.2f} → Now {en['now_px']:,.2f} (still open)  "
                             f"{word} for 1 lot: <b>{money(en['now_pl'])}</b>")
            else:
                lines.append(f"{head}{since}\n   Buy {buy:,.2f} - still open" if buy else f"{head}{since} - still open")
            continue
        buy = ex.get("entry_px") or buy
        out = ex.get("ltp") if ex.get("ltp") is not None else ex.get("est")
        if not buy or not out:
            lines.append(f"{head} - closed"); continue
        pts = out - buy
        wins += pts > 0; losses += pts <= 0
        mark = "✅" if pts > 0 else "❌"
        extra = [f"\U0001F3AF T{tgt}"] if tgt else []
        extra.append(EXIT_WHY.get(ex.get("reason"), ex.get("reason") or ""))
        pl1 = ex.get("pnl")
        res = (f"{'Profit' if pl1 > 0 else 'Loss'} for 1 lot: <b>{money(pl1)}</b>  " if pl1 is not None
               else f"<b>{pts:+,.2f} ({pts / buy:+.1%})</b>  ")
        lines.append(f"{head}\n   Buy {buy:,.2f} → Exit {out:,.2f}  {mark} " + res + "  ".join(x for x in extra if x))
    tot = sum(ex["pnl"] for _, ex, _ in rows if ex is not None and ex.get("pnl") is not None)
    lines += ["", f"Calls: {len(rows)}  |  ✅ {wins}  |  ❌ {losses}"]
    if wins + losses:
        lines.append(f"{'✅' if tot > 0 else '❌'} Final result (closed, 1 lot each): <b>{money(tot)}</b>")
    return "\n".join(lines)


def fmt(e, paper=True):
    return tag(e["strategy"]) + "\n" + _body(e, paper)


def _body(e, paper=True):
    k = e["kind"]
    t = e["time"].strftime("%d %b %H:%M" if e.get("swing") else "%H:%M")
    if k == "watch":
        return (f"{ICON[k]} <b>WATCH</b> ({t})\n{escape(e['text'])}\n"
                f"Lot: 1 ({e['lot']} qty). Nothing to do until then - I will send BUY when it happens.")
    if k == "entry":
        lines = [f"{ICON[k]} <b>BUY {SIDE[e['side']]}</b>" + ("  (swing - carry overnight)" if e.get("swing") else ""),
                 f"<b>{escape(contract(e))}</b>  |  1 lot = {e['lot']} qty",
                 f"Time: {t}  |  {escape(e['name'])} at {e['spot']:,.2f}"]
        if e.get("trigger") is not None:
            lines.append(f"Entry trigger: {escape(e['name'])} {'above' if e['side'] == 'CE' else 'below'} {e['trigger']:,.2f}")
        if e.get("text"):
            lines.append(escape(e["text"]))
        lines.append(escape(e.get("rule", "")))
        ol = option_line(e)
        if ol:
            lines.append(ol)
            lines.append(fee_line(e))
        lines.append(chop_line(e))
        pl = price_line(e)
        if pl and e.get("ltp") is not None:
            lines.append(pl)
        if paper:
            lines.append("<i>Paper trade first - this is an alert, no order was placed.</i>")
        return "\n".join(x for x in lines if x)
    if k == "exit":
        lines = [f"{ICON[k]} <b>EXIT / SELL</b> ({escape(e['reason'])})",
                 f"<b>{escape(contract(e))}</b>",
                 f"Time: {t}  |  {escape(e['name'])} at {e['spot']:,.2f} (entry {e['entry_spot']:,.2f})"]
        pl = price_line(e)
        if pl:
            lines.append(pl)
        if e.get("pnl") is not None:
            lines.append(f"Result for 1 lot: <b>{money(e['pnl'])}</b> after charges"
                         + (" (estimate)" if e.get("pnl_est") else ""))
        return "\n".join(lines)
    if k == "trail":
        return (f"{ICON[k]} <b>STOP MOVED</b> - {escape(e['name'])} {e['strike']:g} {e['side']} ({t})\n"
                f"{escape(e['text'])}"
                + (f"\n\U0001F449 <b>Option SL now about Rs {e['opt_stop']:,.2f}</b>" if e.get("opt_stop") else ""))
    if k == "cancel":
        return f"{ICON[k]} <b>CANCELLED</b> ({t})\n{escape(e['text'])}"
    return f"{ICON['info']} ({t})\n{escape(e.get('text', ''))}"


def opt_costs(buy, sell, txn=0.0003503):
    brok = 40; tx = txn * (buy + sell)
    return brok + 0.001 * sell + tx + 0.18 * (brok + tx) + 0.00003 * buy + 0.000001 * (buy + sell)


def stock_opt_costs(buy, sell):
    brok = 40; tx = 0.0003503 * (buy + sell)
    return brok + 0.0015 * sell + tx + 0.18 * (brok + tx) + 0.00003 * buy + 0.000001 * (buy + sell)


def pnl(entry_px, exit_px, qty, bse=False, stock=False):
    buy, sell = entry_px * qty, exit_px * qty
    if stock:
        return sell - buy - stock_opt_costs(buy, sell)
    return sell - buy - opt_costs(buy, sell, 0.000325 if bse else 0.0003503)
