// Builds src/data.json for the website from the bot's tested results
// (Telegram Bot/backtest_results.json: real historical option prices, 1 lot per trade, after charges).
// If that file isn't on this machine, the existing src/data.json is kept so the site still builds.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const SRC = process.env.BT_JSON || path.resolve(here, "../../../../Telegram Bot/backtest_results.json");
const OUT = path.resolve(here, "../src/data.json");
const SINCE = "2023-01-01";
const GROUP = {
  "Trend Pullback": "intraday", "Trend Rider 15m": "intraday",
  "Trending Expiry": "expiry", "Hero Zero": "expiry", "Gamma Blast": "expiry",
};

if (!fs.existsSync(SRC)) {
  if (fs.existsSync(OUT)) { console.log("tested results not found - keeping existing src/data.json"); process.exit(0); }
  console.error("tested results not found: " + SRC); process.exit(1);
}

const r = (x) => Math.round(x);
function stats(tr) {
  const wins = tr.filter((t) => t.p > 0).map((t) => t.p);
  const loss = tr.filter((t) => t.p < 0).map((t) => -t.p);
  const sum = (a) => a.reduce((s, x) => s + x, 0);
  const net = sum(tr.map((t) => t.p));
  const days = {};
  for (const t of tr) days[t.d] = (days[t.d] || 0) + t.p;
  let cum = 0, peak = 0, dd = 0;
  for (const d of Object.keys(days).sort()) { cum += days[d]; peak = Math.max(peak, cum); dd = Math.min(dd, cum - peak); }
  const months = {};
  for (const t of tr) months[t.d.slice(0, 7)] = (months[t.d.slice(0, 7)] || 0) + t.p;
  const mv = Object.values(months);
  return {
    n: tr.length, net: r(net), win: tr.length ? +(wins.length / tr.length * 100).toFixed(1) : 0,
    pf: loss.length ? +(sum(wins) / sum(loss)).toFixed(2) : 0, dd: r(dd),
    best: r(Math.max(...tr.map((t) => t.p))), avg: tr.length ? r(net / tr.length) : 0,
    mplus: mv.filter((v) => v > 0).length, mn: mv.length,
  };
}

const raw = JSON.parse(fs.readFileSync(SRC, "utf8"));
const S = raw.strategies.map((s) => ({
  name: s.name, group: GROUP[s.name] || "intraday", tr: s.trades.filter((t) => t.d >= SINCE),
}));
const all = S.flatMap((s) => s.tr).sort((a, b) => a.d.localeCompare(b.d));
const months = [...new Set(all.map((t) => t.d.slice(0, 7)))].sort();
const series = (trs) => {
  const m = {};
  for (const t of trs) m[t.d.slice(0, 7)] = (m[t.d.slice(0, 7)] || 0) + t.p;
  let c = 0;
  return months.map((k) => r((c += m[k] || 0)));
};
const monthly = {}, years = {};
for (const t of all) {
  monthly[t.d.slice(0, 7)] = (monthly[t.d.slice(0, 7)] || 0) + t.p;
  years[t.d.slice(0, 4)] = (years[t.d.slice(0, 4)] || 0) + t.p;
}
for (const k in monthly) monthly[k] = r(monthly[k]);
for (const k in years) years[k] = r(years[k]);

const data = {
  since: SINCE, last: all.at(-1).d, totals: stats(all),
  strategies: S.map((s) => ({ name: s.name, group: s.group, ...stats(s.tr) })),
  months,
  series: {
    total: series(all),
    intraday: series(S.filter((s) => s.group === "intraday").flatMap((s) => s.tr)),
    expiry: series(S.filter((s) => s.group === "expiry").flatMap((s) => s.tr)),
  },
  monthly, years,
};
fs.writeFileSync(OUT, JSON.stringify(data));
console.log(`src/data.json - ${data.totals.n} trades, net ${data.totals.net}, to ${data.last}`);
