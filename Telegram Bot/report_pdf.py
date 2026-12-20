"""Day report PDF of the alerts the bot sent (same large-font colourful landscape style as daily_trades_pdf.py)."""
import os, datetime as dt
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak
from pdfstyle import H, H2, P, SM, B, table, PAGE, fit
from html import escape

import messages as M

ORDER = [("Index intraday - Trend Pullback", ("Trend Pullback",)),
         ("Index intraday - Trend Rider 15m", ("Trend Rider 15m",)),
         ("Index intraday - Improved Rules 1h", ("Improved Rules 1h",)),
         ("Index - BTST CE / PE (overnight)", ("BTST CE", "BTST PE")),
         ("Expiry - Trending Expiry", ("Trending Expiry",)), ("Expiry - Hero Zero", ("Hero Zero",)),
         ("Expiry - Gamma Blast", ("Gamma Blast",)),
         ("Stock intraday - Best Stock Selection", ("Best Stock Selection",)),
         ("Stock intraday - Stocks-in-Play", ("Stocks-in-Play",)),
         ("Index swing - Swing Index Options", ("Swing Index Options",)),
         ("Stock swing - Momentum Burst Swing", ("Momentum Burst Swing",))]


def _px(e):
    return e.get("ltp") if e.get("ltp") is not None else e.get("est")


def rows_from_events(events):
    entries = {e["id"]: e for e in events if e["kind"] == "entry"}
    exits = {e["id"].replace("|exit", "|entry"): e for e in events if e["kind"] == "exit"}
    rows = []
    for eid, en in sorted(entries.items(), key=lambda kv: kv[1]["time"]):
        ex = exits.get(eid)
        ep = _px(en); xp = _px(ex) if ex else None
        est = en.get("ltp") is None or (ex is not None and ex.get("ltp") is None)
        net = M.pnl(ep, xp, en["lot"], en["name"] == "SENSEX", en.get("stock", False)) if (ep and xp) else None
        rows.append(dict(s=en["strategy"], ins=M.contract(en), et=en["time"].strftime("%H:%M"),
                         xt=ex["time"].strftime("%H:%M") if ex else "open", ep=ep, xp=xp, q=en["lot"], net=net, est=est,
                         why=ex["reason"] if ex else ("carried overnight" if en["strategy"].startswith("BTST")
                                                      else ("held (swing)" if en.get("swing") else "still open"))))
    for eid, ex in exits.items():                     # exits of positions opened on an earlier day (BTST, swing)
        if eid not in entries:
            ep = ex.get("entry_px"); xp = _px(ex)
            net = M.pnl(ep, xp, ex["lot"], ex["name"] == "SENSEX", ex.get("stock", False)) if (ep and xp) else None
            rows.insert(0, dict(s=ex["strategy"], ins=M.contract(ex), et="earlier day", xt=ex["time"].strftime("%H:%M"), ep=ep,
                                xp=xp, q=ex["lot"], net=net, est=ex.get("ltp") is None, why=ex["reason"]))
    return rows


def build(day, events, out_dir, replay=False):
    label = " (replay from saved data)" if replay else ""
    os.makedirs(out_dir, exist_ok=True)
    rows = rows_from_events(events)
    total = sum(r["net"] for r in rows if r["net"] is not None)
    any_est = any(r["est"] for r in rows)
    title = f"Bot Alerts - {day:%d %b %Y}"
    story = [Paragraph(title, H),
             Paragraph(f"Every alert the trade-alert bot sent on {day:%A %d %b %Y}{label} &nbsp;|&nbsp; 1 lot per trade &nbsp;|&nbsp; "
                       "paper trading - the bot places no order by itself", SM), Paragraph("Summary", H2)]
    sm = [["Strategy", "Trades", "Result", "Net P&L"]]
    for name, keys in ORDER:
        rr = [r for r in rows if r["s"] in keys]
        done = [r for r in rr if r["net"] is not None]
        n = sum(r["net"] for r in done)
        res = "No signal" if not rr else ("Open" if not done else (("Win" if n > 0 else "Loss") if len(done) == 1
                                                                    else f"{sum(r['net'] > 0 for r in done)} of {len(done)} won"))
        sm.append([name, str(len(rr)), res, M.money(n) if done else "Rs 0"])
    sm.append(["Total (closed trades)", str(len(rows)), "", M.money(total)])
    story += [table(sm, [100 * mm, 22 * mm, 38 * mm, 40 * mm], font=9.0,
                    extra=[("FONT", (0, len(sm) - 1), (-1, len(sm) - 1), "Helvetica-Bold", 12.4)]), Spacer(1, 8)]
    if rows:
        story += [PageBreak(), Paragraph("All trades", H2)]
        tr = [["Strategy", "Instrument", "Entry", "Exit", "Entry price", "Exit price", "Qty", "Investment", "Net P&L", "Net P&L %",
               "Cumulative", "Exit reason"]]
        cum = 0
        for r in rows:
            if r["net"] is not None:
                cum += r["net"]
            val = (r["ep"] or 0) * r["q"]
            tr.append([r["s"], r["ins"], r["et"], r["xt"], f"{r['ep']:,.2f}" if r["ep"] else "-",
                       f"{r['xp']:,.2f}" if r["xp"] else "-", f"{r['q']:,}", M.money(val),
                       M.money(r["net"]) if r["net"] is not None else "-",
                       f"{r['net'] / val * 100:+.1f}%" if (r["net"] is not None and val) else "-",
                       M.money(cum) if r["net"] is not None else "-", r["why"]])
        tr.append(["Total", "", "", "", "", "", "", "", M.money(total), "", M.money(total), ""])
        story.append(table(tr, fit([28 * mm, 36 * mm, 11 * mm, 11 * mm, 15 * mm, 15 * mm, 10 * mm, 18 * mm, 17 * mm, 14 * mm,
                                    18 * mm, 24 * mm]), font=6.6, right_from=4,
                           extra=[("FONT", (0, len(tr) - 1), (-1, len(tr) - 1), "Helvetica-Bold", 8.4)]))
    info = [e for e in events if e["kind"] in ("info", "cancel")]
    if info:
        story += [Paragraph("No trade / skipped", H2)]
        story += [Paragraph(f"<b>{escape(e['strategy'])} {e['time']:%H:%M}:</b> {escape(e.get('text', ''))}", B, bulletText="•")
                  for e in sorted(info, key=lambda x: x["time"])]
    story += [Spacer(1, 10), Paragraph(
        ("Prices: live option prices from Kite at the moment of each alert" if not any_est else
         "Prices marked from a MODEL ESTIMATE (Black-Scholes with India VIX) where no live price was available, e.g. in replay "
         "mode; real fills can differ") +
        ". Charges include brokerage, STT, exchange, SEBI, stamp and GST. 1 lot per trade (NIFTY 65, SENSEX 20). "
        "Paper-trade first. Not investment advice.", SM)]

    def footer(cv, doc):
        cv.saveState(); cv.setFont("Helvetica", 8); cv.setFillColor(colors.HexColor("#52514e"))
        cv.drawString(15 * mm, 9 * mm, f"{title} - alert log. Not investment advice.")
        cv.drawRightString(PAGE[0] - 15 * mm, 9 * mm, f"Page {doc.page}"); cv.restoreState()

    out = os.path.join(out_dir, f"Bot Alerts - {day:%d %b %Y}" + (" - Replay" if replay else "") + ".pdf")
    SimpleDocTemplate(out, pagesize=PAGE, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=16 * mm,
                      title=title).build(story, onFirstPage=footer, onLaterPages=footer)
    return out
