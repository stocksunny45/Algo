"""Builds backtest_results.json for the dashboard's "Tested results" tab from the final results workbooks
(real historical NSE/BSE option prices) in ..\\Algo\\Intraday. Every trade is 1 lot, net of charges.

    python make_backtest.py            -> writes backtest_results.json next to this file
Run it again whenever a results workbook changes, then copy backtest_results.json to the server."""
import os, json, datetime as dt

import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
ALGO = os.path.join(HERE, "..", "ALL IN ONE")

SOURCES = [   # strategy name as in the bot, group, workbook, sheet
    ("Trend Pullback", "INDEX_INTRADAY", "Part1/Intraday/Index Options Strategy/Trend Pullback Normal/Trend Pullback Index Options.xlsx", "All trades"),
    ("Trend Rider 15m", "INDEX_INTRADAY", "Trend Rider 15m/Trend Rider 15m Final/Trend Rider 15m - Final Results.xlsx", "Every trade"),
    ("Trending Expiry", "EXPIRY", "Part1/Intraday/Expiry Strategy/Trending Expiry/Trending Expiry Options Normal/Trending Expiry Options.xlsx", "All trades"),
    ("Hero Zero", "EXPIRY", "Part1/Intraday/Expiry Strategy/Hero Zero Gamma Blast/Hero Zero Expiry Options Normal/Hero Zero Expiry Options.xlsx", "All trades"),
    ("Gamma Blast", "EXPIRY", "Part1/Intraday/Expiry Strategy/Gamma Blast/Gamma Blast Final/Gamma Blast - Final Results.xlsx", "All trades"),
]


def _rows(path, sheet):
    ws = openpyxl.load_workbook(os.path.join(ALGO, path), data_only=True, read_only=True)[sheet]
    it = ws.iter_rows(values_only=True)
    head = [str(h).strip() if h is not None else "" for h in next(it)]
    for r in it:
        if any(v is not None for v in r):
            yield dict(zip(head, r))


def _d(v):
    return (v.date() if isinstance(v, dt.datetime) else v if isinstance(v, dt.date)
            else dt.date.fromisoformat(str(v)[:10]))


def _hm(v):
    return v.strftime("%H:%M") if isinstance(v, (dt.datetime, dt.time)) else str(v or "")[:5]


def _side(s):
    s = str(s).upper()
    return "CE" if s in ("CE", "CALL") else "PE" if s in ("PE", "PUT") else s


def _num(v):
    return round(float(v), 2) if v not in (None, "") else None


def trades(strategy, path, sheet):
    out = []
    for r in _rows(path, sheet):
        if strategy == "Trend Pullback":
            out.append(dict(d=_d(r["Date"]), ix=r["Index"], c=f"{r['Strike']} {_side(r['Side'])}", ti=_hm(r["Entry time"]),
                            to=_hm(r["Exit time"]), b=_num(r["Premium entry"]), s=_num(r["Premium exit"]), q=r["Lot"],
                            p=_num(r["Net P&L"]), why=""))
        elif strategy == "Trend Rider 15m":          # the live bot uses the trailing-stop version
            out.append(dict(d=_d(r["Entry"]), ix=r["Index"], c=f"{r['Strike']} {_side(r['Side'])}", ti=_hm(r["Entry"]),
                            to=_hm(r["Exit"]), b=_num(r["Entry premium"]), s=_num(r["Exit premium"]), q=r["Qty"],
                            p=_num(r["Net P&L"]), why=str(r.get("Exit reason") or "")))
        elif strategy in ("Trending Expiry", "Hero Zero"):
            out.append(dict(d=_d(r["Entry date"]), ix=r["Name"], c=str(r["Side"]), ti=_hm(r["Entry time"]),
                            to=_hm(r["Exit time"]), b=_num(r["Entry"]), s=_num(r["Exit"]), q=r["Qty"],
                            p=_num(r["Net p&l"]), why=str(r.get("Reason") or "")))
        elif strategy == "Gamma Blast":                 # the bot buys the ATM strike
            out.append(dict(d=_d(r["Date"]), ix=r["Index"], c=str(r["ATM strike"]), ti=_hm(r["Buy time"]),
                            to=_hm(r["Sell time"]), b=_num(r["ATM entry premium"]), s=_num(r["ATM exit premium"]), q=r["Lot"],
                            p=_num(r["ATM P&L"]), why=str(r.get("Exit reason") or "")))
    out = [t for t in out if t["p"] is not None]
    out.sort(key=lambda t: (t["d"], t["ti"]))
    for t in out:
        t["d"] = t["d"].isoformat()
    return out


def main():
    res = dict(made=dt.datetime.now().strftime("%d %b %Y %H:%M"),
               note="Real historical option prices, 1 lot per trade, after brokerage and charges.", strategies=[])
    for name, group, path, sheet in SOURCES:
        t = trades(name, path, sheet)
        res["strategies"].append(dict(name=name, group=group, source=os.path.basename(path), trades=t))
        print(f"{name:<20} {len(t):>5} trades  {t[0]['d']} .. {t[-1]['d']}  net Rs {sum(x['p'] for x in t):>10,.0f}")
    out = os.path.join(HERE, "backtest_results.json")
    json.dump(res, open(out, "w", encoding="utf-8"), separators=(",", ":"))
    print("wrote", out, f"{os.path.getsize(out) // 1024} KB")


if __name__ == "__main__":
    main()
