"""Builds index.html - the Momentum Hunt website - with the tested-results figures taken from the bot's
backtest_results.json (real historical option prices, 1 lot per trade, after charges, Jan 2023 onward).

    python make_site.py
Contact details and the dashboard link are set in CONFIG below."""
import os, json, html, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
BT = os.path.join(HERE, "..", "..", "Telegram Bot", "backtest_results.json")

CONFIG = dict(
    dashboard_url="https://app.momemtumhunt.com/dashboard",
    email="",            # e.g. hello@momentumhunt.in  - empty = not shown
    phone="",            # e.g. +91 98xxxxxxx         - empty = not shown
    whatsapp="",         # digits only, e.g. 9198xxxxxxxx - empty = not shown
    sebi_reg="",         # SEBI registration no., if/when you have one - empty = not shown
    since="2023-01-01",
)

GROUP = {"Trend Pullback": "intraday", "Trend Rider 15m": "intraday",
         "Trending Expiry": "expiry", "Hero Zero": "expiry", "Gamma Blast": "expiry"}
ABOUT = {
    "Trend Pullback": "Joins the day's trend on NIFTY and SENSEX after a healthy pullback - buys the option once the move resumes.",
    "Trend Rider 15m": "15-minute breakout rules on NIFTY and SENSEX with a trailing stop that locks in profit as the move runs.",
    "Trending Expiry": "Expiry-day momentum: enters at midday when the index is trending, rides it into the close.",
    "Hero Zero": "Small, cheap out-of-the-money bets late on expiry day - most expire, a few multiply many times.",
    "Gamma Blast": "Catches the fast gamma moves of expiry afternoons with at-the-money options and a strict exit.",
}


def inr(x):
    """Indian digit grouping: 1019161 -> 10,19,161"""
    neg, x = x < 0, abs(int(round(x)))
    s = str(x)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "₹" + s


def stats(tr):
    wins = [t["p"] for t in tr if t["p"] > 0]; loss = [-t["p"] for t in tr if t["p"] < 0]
    net = sum(t["p"] for t in tr)
    days = {}
    for t in tr:
        days[t["d"]] = days.get(t["d"], 0) + t["p"]
    cum = peak = dd = 0
    for d in sorted(days):
        cum += days[d]; peak = max(peak, cum); dd = min(dd, cum - peak)
    months = {}
    for t in tr:
        months[t["d"][:7]] = months.get(t["d"][:7], 0) + t["p"]
    return dict(n=len(tr), net=net, win=len(wins) / len(tr) * 100 if tr else 0, pf=sum(wins) / sum(loss) if loss else 0,
                dd=dd, mplus=sum(1 for v in months.values() if v > 0), mn=len(months))


def main():
    data = json.load(open(BT, encoding="utf-8"))
    S = []
    for s in data["strategies"]:
        tr = [t for t in s["trades"] if t["d"] >= CONFIG["since"]]
        S.append(dict(name=s["name"], group=GROUP.get(s["name"], "intraday"), tr=tr, st=stats(tr)))
    allt = sorted([t for s in S for t in s["tr"]], key=lambda t: t["d"])
    T = stats(allt)
    last = allt[-1]["d"]
    # monthly cumulative series for the chart
    months = sorted({t["d"][:7] for t in allt})
    def series(trs):
        m = {}
        for t in trs:
            m[t["d"][:7]] = m.get(t["d"][:7], 0) + t["p"]
        c, out = 0, []
        for k in months:
            c += m.get(k, 0); out.append(round(c))
        return out
    chart = dict(months=months, total=series(allt),
                 intraday=series([t for s in S if s["group"] == "intraday" for t in s["tr"]]),
                 expiry=series([t for s in S if s["group"] == "expiry" for t in s["tr"]]))
    years = {}
    for t in allt:
        years[t["d"][:4]] = years.get(t["d"][:4], 0) + t["p"]

    cards = "".join(f"""
      <article class="strat {s['group']}">
        <div class="tag">{'Index intraday' if s['group'] == 'intraday' else 'Expiry day'}</div>
        <h3>{html.escape(s['name'])}</h3>
        <p>{html.escape(ABOUT.get(s['name'], ''))}</p>
        <dl><div><dt>Net P&amp;L</dt><dd class="up">{inr(s['st']['net'])}</dd></div>
            <div><dt>Trades</dt><dd>{s['st']['n']:,}</dd></div>
            <div><dt>Win rate</dt><dd>{s['st']['win']:.1f}%</dd></div>
            <div><dt>Profit factor</dt><dd>{s['st']['pf']:.2f}</dd></div>
            <div><dt>Worst drawdown</dt><dd class="dn">{inr(s['st']['dd'])}</dd></div></dl>
      </article>""" for s in S)
    yrs = "".join(f'<div class="yr"><span>{y}</span><b class="{"up" if v >= 0 else "dn"}">{inr(v)}</b></div>' for y, v in sorted(years.items()))
    contact = []
    if CONFIG["email"]:
        contact.append(f'<a class="btn ghost" href="mailto:{html.escape(CONFIG["email"])}">✉ {html.escape(CONFIG["email"])}</a>')
    if CONFIG["phone"]:
        contact.append(f'<a class="btn ghost" href="tel:{html.escape(CONFIG["phone"].replace(" ", ""))}">☎ {html.escape(CONFIG["phone"])}</a>')
    if CONFIG["whatsapp"]:
        contact.append(f'<a class="btn wa" href="https://wa.me/{html.escape(CONFIG["whatsapp"])}" rel="noopener">WhatsApp us</a>')
    contact_html = "".join(contact) or '<p class="mut">Contact details coming soon.</p>'
    sebi = (f'SEBI Registration No.: {html.escape(CONFIG["sebi_reg"])}. ' if CONFIG["sebi_reg"] else "")
    lastf = dt.date.fromisoformat(last).strftime("%b %Y")

    page = open(os.path.join(HERE, "template.html"), encoding="utf-8").read()
    rep = {
        "%%NET%%": inr(T["net"]), "%%TRADES%%": f"{T['n']:,}", "%%WIN%%": f"{T['win']:.1f}%", "%%PF%%": f"{T['pf']:.2f}",
        "%%DD%%": inr(T["dd"]), "%%MPLUS%%": f"{T['mplus']} of {T['mn']}", "%%CARDS%%": cards, "%%YEARS%%": yrs,
        "%%LAST%%": lastf, "%%CHART%%": json.dumps(chart, separators=(",", ":")), "%%CONTACT%%": contact_html,
        "%%SEBI%%": sebi, "%%DASH%%": html.escape(CONFIG["dashboard_url"]), "%%YEAR%%": str(dt.date.today().year),
    }
    for k, v in rep.items():          # the personal version leaves out %%CONTACT%% and %%SEBI%%
        page = page.replace(k, v)
    assert "%%" not in page, "unfilled placeholder"
    open(os.path.join(HERE, "index.html"), "w", encoding="utf-8").write(page)
    print(f"index.html written - {T['n']} trades, net {inr(T['net'])}, data to {last}")


if __name__ == "__main__":
    main()
