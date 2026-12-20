"""Writes "Tested Results.html" - a single file (no server, no login) with the dashboard's Tested results view:
filters, summary, growth chart, by-strategy, yearly, monthly and latest trades. Data comes from
backtest_results.json (run make_backtest.py first if a results workbook changed).

    python make_results_html.py"""
import os, re, json

import dashboard as D
from html_prerender import prerender

HERE = os.path.dirname(os.path.abspath(__file__))
data = json.load(open(os.path.join(HERE, "backtest_results.json"), encoding="utf-8"))

page = D.PAGE_HTML
body = page[page.index('<div id="bt"'):page.index('<div id="live">')]
body = body.replace('style="display:none"', "", 1)
js = page[page.index("// ---------------------------------------------------------------- tested results"):page.index("load();setInterval")]
helpers = page[page.index("const $=id=>"):page.index("async function post")]
js = js.replace("async function loadBT(){", "async function loadBT_unused(){")

html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sunny Alerts - Tested Results</title><style>{D._STYLE}</style></head><body><div class="wrap">
<h1>Sunny Alerts - Index &amp; Expiry Option Strategies</h1>
<div class="mut" style="margin-bottom:10px">Backtest on real historical option prices. Past results do not guarantee future returns.</div>
{body}</div>
<script>
{helpers}
{js}
BT={json.dumps(data, separators=(",", ":")).replace("</", "<\\/")};
$('fs').innerHTML='<option value="">All strategies</option>'+BT.strategies.map(s=>`<option>${{esc(s.name)}}</option>`).join('');
renderBT();
</script></body></html>"""
out = os.path.join(HERE, "Tested Results.html")
open(out, "w", encoding="utf-8").write(prerender(html))
print("wrote", out, f"{os.path.getsize(out) // 1024} KB")
