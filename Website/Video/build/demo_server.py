"""Demo dashboard for the explainer video: client view with SAMPLE data only (no real accounts).
Run:  python demo_server.py   ->  http://localhost:8799/dashboard"""
import json, os, sys, random, datetime as dt
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "Telegram Bot"))
from aiohttp import web
import dashboard as D

random.seed(7)
days, d = [], dt.date(2026, 9, 1)
while d <= dt.date(2026, 12, 18):
    if d.weekday() < 5:
        days.append(dict(day=d.isoformat(), pnl=round(random.gauss(220, 1500), 2), n=random.randint(1, 4)))
    d += dt.timedelta(days=1)
months = {}
for x in days:
    m = months.setdefault(x["day"][:7], dict(month=x["day"][:7], n=0, pnl=0.0)); m["n"] += x["n"]; m["pnl"] += x["pnl"]
recent = [dict(day="2026-12-18", contract="NIFTY 25750 CE 22-Dec", qty=130, buy=128.05, sell=159.35, pnl=4069.0),
          dict(day="2026-12-17", contract="SENSEX 83300 CE 17-Dec", qty=40, buy=210.10, sell=310.11, pnl=4000.4),
          dict(day="2026-12-17", contract="NIFTY 25550 CE 22-Dec", qty=130, buy=212.95, sell=183.75, pnl=-3796.0),
          dict(day="2026-12-16", contract="SENSEX 84000 PE 17-Dec", qty=40, buy=348.95, sell=499.08, pnl=6005.2),
          dict(day="2026-12-16", contract="NIFTY 25800 PE 22-Dec", qty=130, buy=179.65, sell=227.90, pnl=6272.5),
          dict(day="2026-12-15", contract="NIFTY 25900 PE 15-Dec", qty=130, buy=99.35, sell=141.69, pnl=5504.2)]
HIST = dict(days=days, months=list(months.values()), total=round(sum(x["pnl"] for x in days), 2),
            trades=sum(x["n"] for x in days), recent=recent, since="2026-09-01")
CLIENT = dict(name="Demo Client", employee="", broker="Zerodha", mode="paper", status="active", capital=100000, lots=2,
              strategies={"Trend Pullback": 2, "Trend Rider 15m": 2}, max_loss=0, realized=4000.4, mtm=1612.0,
              open=[dict(contract="NIFTY 25750 CE 22-Dec", t="13:50", qty=130, buy=128.05, ltp=140.45, pnl=1612.0)],
              closed=[dict(client="Demo Client", contract="SENSEX 83300 CE 17-Dec", strategy="Trend Rider 15m", reason="trail SL",
                           t_in="11:55", t_out="12:12", qty=40, buy=210.10, sell=310.11, pnl=4000.4)])
SNAP = dict(role="client", user="Demo Client", session="today", can_pw=True, employees={}, now="18 Dec 14:05:12", mode="paper",
            groups=["INDEX_INTRADAY"], kite=True, paused=False, last_scan="14:05", prices_live=True, clients=[CLIENT], history=HIST,
            problems=[], strat=[], lot_table=[[100000, 2]], known=[], enq_new=0)
MK = json.load(open(os.path.join(HERE, "mk_demo.json"), encoding="utf-8"))

async def page(r):
    html = D.PAGE_HTML if not r.query.get("login") else D.LOGIN_HTML.replace("{{ERR}}", "")
    # video recording: let the recorder step the background exactly once per frame
    html = html.replace('function loop(ts){if(!document.hidden&&ts-last>=40){last=ts;step();draw()}requestAnimationFrame(loop)}', 'window.__bgfxTick=function(){step();draw()};function loop(ts){if(!window.__REC&&!document.hidden&&ts-last>=40){last=ts;step();draw()}requestAnimationFrame(loop)}')
    return web.Response(text=html, content_type="text/html")
async def api(r): return web.json_response(SNAP)
async def mk(r): return web.json_response(MK)
async def empty(r): return web.json_response({})
app = web.Application()
app.router.add_get("/dashboard", page); app.router.add_get("/dashboard/api", api); app.router.add_get("/dashboard/market", mk)
app.router.add_route("*", "/{tail:.*}", empty)
web.run_app(app, port=8799, print=None)
