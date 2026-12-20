"""Writes "Dashboard.html" - the whole client dashboard (Live today + Tested results) as ONE offline file.
It is a snapshot: the live part shows the data saved in a snapshot JSON (from /dashboard/api), the
tested part shows backtest_results.json. Buttons (Exit all, Stop/Start, Log out) are switched off.

    python make_dashboard_html.py snapshot.json [output.html]"""
import os, sys, json

import dashboard as D
from html_prerender import prerender

HERE = os.path.dirname(os.path.abspath(__file__))


def build(snapshot, out):
    snap = json.load(open(snapshot, encoding="utf-8"))
    bt = json.load(open(os.path.join(HERE, "backtest_results.json"), encoding="utf-8"))
    js = lambda o: json.dumps(o, separators=(",", ":")).replace("</", "<\\/")
    page = D.PAGE_HTML
    stub = (f"<script>const _SNAP={js(snap)};const _BT={js(bt)};\n"
            "window.fetch=async u=>({status:200,json:async()=>String(u).includes('backtest')?_BT:_SNAP});\n"
            "</script>\n<script>")
    page = page.replace("<script>", stub, 1)
    page = page.replace("async function post(body){", "async function post(body){alert('This is a saved copy - buttons work only on the live dashboard.');return;", 1)
    TAIL = "load();setInterval(load,5000);if(localStorage.getItem('dashTab')==='bt')tab('bt');"
    assert TAIL in page, "dashboard script tail changed - update make_dashboard_html.py"
    page = page.replace(TAIL, "load();loadBT();", 1)          # draw both tabs for the pre-render
    banner = (f'<div class="warn" style="background:#0e2a33;border-color:#155e75;color:#a5f3fc">Saved copy of the dashboard - '
              f'live data as of {snap.get("now", "?")}, tested results up to the latest backtest. Buttons are off.</div>')
    page = page.replace('<div class="tabs">', banner + '<div class="tabs">', 1)
    page = page.replace('<button class="btn red" onclick="killAll()">EXIT ALL</button>', "", 1)
    page = page.replace('<form method="post" action="/dashboard/logout" style="display:inline"><button class="btn">Log out</button></form>', "", 1)
    assert "EXIT ALL</button>" not in page and "Log out</button>" not in page, "dashboard header changed - update make_dashboard_html.py"
    page = page.replace("<title>Sunny Alerts - Dashboard</title>", "<title>Sunny Alerts - Dashboard (saved copy)</title>", 1)
    page = prerender(page)
    # without JavaScript both parts are shown one under the other; with JavaScript the tabs work as usual
    page = page.replace('<div id="bt" style="display:none">', '<div id="bt">', 1)
    page = page.replace("load();loadBT();", "load();tab(localStorage.getItem('dashTab')||'live');", 1)
    open(out, "w", encoding="utf-8").write(page)
    print("wrote", out, f"{os.path.getsize(out) // 1024} KB")


if __name__ == "__main__":
    build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "Dashboard.html"))
