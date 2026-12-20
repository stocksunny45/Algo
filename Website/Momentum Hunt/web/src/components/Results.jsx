import { useState } from "react";
import { motion } from "motion/react";
import { inr, inrShort, monthName, MONTHS } from "../util";
import { Counter, Reveal, SectionHead } from "./bits";

const SER = [
  { k: "total", label: "All strategies", color: "#ffffff" },
  { k: "intraday", label: "Index intraday", color: "#ff5b1f" },
  { k: "expiry", label: "Expiry day", color: "#ffb547" },
];

function Chart({ data }) {
  const [on, setOn] = useState({ total: true, intraday: true, expiry: true });
  const [hover, setHover] = useState(null);
  const W = 800, H = 340, pl = 62, pr = 18, pt = 20, pb = 34, n = data.months.length;
  const vis = SER.filter((s) => on[s.k]);
  const vals = vis.flatMap((s) => data.series[s.k]).concat(0);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const X = (i) => pl + (i / (n - 1)) * (W - pl - pr);
  const Y = (v) => pt + ((hi - v) / (hi - lo || 1)) * (H - pt - pb);
  const path = (a) => a.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("");
  const scale = `${lo}-${hi}`;               // re-draw the lines when the scale changes
  const move = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const x = ((e.clientX - r.left) / r.width) * W;
    setHover(Math.max(0, Math.min(n - 1, Math.round(((x - pl) / (W - pl - pr)) * (n - 1)))));
  };
  const toggle = (k) => setOn((o) => (Object.values({ ...o, [k]: !o[k] }).some(Boolean) ? { ...o, [k]: !o[k] } : o));

  return (
    <div className="card chart">
      <div className="chips">
        {SER.map((s) => (
          <button key={s.k} className={"chip" + (on[s.k] ? " on" : "")} onClick={() => toggle(s.k)} style={{ "--c": s.color }}>
            <i />{s.label}
          </button>
        ))}
      </div>
      <div className="plot" onPointerMove={move} onPointerLeave={() => setHover(null)}>
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Cumulative tested profit by month">
          <defs>
            <linearGradient id="area" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="#ff5b1f" stopOpacity="0.4" /><stop offset="1" stopColor="#ff5b1f" stopOpacity="0" />
            </linearGradient>
          </defs>
          {[0, 1, 2, 3, 4].map((i) => {
            const v = lo + ((hi - lo) * i) / 4;
            return (
              <g key={i}>
                <line x1={pl} x2={W - pr} y1={Y(v)} y2={Y(v)} stroke="rgba(255, 255, 255, 0.066)" />
                <text x={pl - 8} y={Y(v) + 4} textAnchor="end">{inrShort(v)}</text>
              </g>
            );
          })}
          {data.months.map((m, i) => m.endsWith("-01") && (
            <g key={m}>
              <line x1={X(i)} x2={X(i)} y1={pt} y2={H - pb} stroke="rgba(255, 255, 255, 0.055)" />
              <text x={X(i) + 4} y={H - 12}>{m.slice(0, 4)}</text>
            </g>
          ))}
          {on.total && (
            <motion.path key={"a" + scale} d={`${path(data.series.total)}L${X(n - 1)},${Y(Math.max(lo, 0))}L${X(0)},${Y(Math.max(lo, 0))}Z`}
                         fill="url(#area)" initial={{ opacity: 0 }} whileInView={{ opacity: 1 }} viewport={{ once: true }} transition={{ duration: 1.2, delay: 0.8 }} />
          )}
          {[...vis].reverse().map((s) => (
            <motion.path key={s.k + scale} d={path(data.series[s.k])} fill="none" stroke={s.color} strokeWidth={s.k === "total" ? 3 : 2}
                         strokeLinejoin="round" strokeLinecap="round"
                         initial={{ pathLength: 0 }} whileInView={{ pathLength: 1 }} viewport={{ once: true }} transition={{ duration: 2, ease: "easeInOut" }} />
          ))}
          {hover !== null && (
            <g>
              <line x1={X(hover)} x2={X(hover)} y1={pt} y2={H - pb} stroke="rgba(255,255,255,.35)" strokeDasharray="4 4" />
              {vis.map((s) => <circle key={s.k} cx={X(hover)} cy={Y(data.series[s.k][hover])} r="5" fill={s.color} stroke="#050505" strokeWidth="2" />)}
            </g>
          )}
        </svg>
        {hover !== null && (
          <div className={"tip" + (hover > n / 2 ? " left" : "")} style={{ left: `${(X(hover) / W) * 100}%` }}>
            <b>{monthName(data.months[hover])}</b>
            {vis.map((s) => (
              <div key={s.k}><i style={{ background: s.color }} />{s.label}<span>{inr(data.series[s.k][hover])}</span></div>
            ))}
            <div className="mut">This month: <span className={data.monthly[data.months[hover]] >= 0 ? "up" : "dn"}>{inr(data.monthly[data.months[hover]] || 0)}</span></div>
          </div>
        )}
      </div>
      <p className="hint">Tap or hover the chart to see any month. Tap the coloured buttons to show or hide a line.</p>
    </div>
  );
}

function Years({ data }) {
  const ys = Object.entries(data.years).sort();
  const max = Math.max(...ys.map(([, v]) => Math.abs(v)));
  const t = data.totals;
  return (
    <div className="card years">
      <div className="eyebrow sm">Year by year</div>
      {ys.map(([y, v], i) => (
        <div className="yr" key={y}>
          <span>{y}</span>
          <div className="bar"><motion.i className={v >= 0 ? "pos" : "neg"} initial={{ width: 0 }} whileInView={{ width: `${(Math.abs(v) / max) * 100}%` }}
                                         viewport={{ once: true }} transition={{ duration: 1.1, delay: 0.15 * i, ease: [0.16, 1, 0.3, 1] }} /></div>
          <b className={v >= 0 ? "up" : "dn"}><Counter value={v} format={inr} /></b>
        </div>
      ))}
      <div className="kvs">
        <div className="kv"><span>Worst drawdown</span><b className="dn">{inr(t.dd)}</b></div>
        <div className="kv"><span>Profitable months</span><b>{t.mplus} of {t.mn}</b></div>
        <div className="kv"><span>Lots per trade</span><b>1 (scales with capital)</b></div>
      </div>
    </div>
  );
}

function Heatmap({ data }) {
  const years = [...new Set(data.months.map((m) => m.slice(0, 4)))];
  const max = Math.max(...Object.values(data.monthly).map(Math.abs));
  const [sel, setSel] = useState(null);
  return (
    <Reveal className="card heat">
      <div className="heathead">
        <div className="eyebrow sm">Every month, at a glance</div>
        <div className="mut small">{sel ? <>{monthName(sel)}: <b className={data.monthly[sel] >= 0 ? "up" : "dn"}>{inr(data.monthly[sel] ?? 0)}</b></> : "Green = profit, red = loss. Tap a month."}</div>
      </div>
      <div className="hgrid">
        <span />
        {MONTHS.map((m) => <span className="hm" key={m}>{m.slice(0, 1)}<em>{m.slice(1)}</em></span>)}
        {years.map((y, yi) => [
          <span className="hy" key={y}>{y}</span>,
          ...MONTHS.map((_, mi) => {
            const k = `${y}-${String(mi + 1).padStart(2, "0")}`;
            const v = data.monthly[k];
            const a = v === undefined ? 0 : 0.18 + 0.82 * Math.min(1, Math.abs(v) / max);
            const bg = v === undefined ? "rgba(255, 255, 255, 0.033)" : v >= 0 ? `rgba(34,227,154,${a})` : `rgba(255,85,119,${a})`;
            return (
              <motion.button key={k} className={"cell" + (sel === k ? " sel" : "")} style={{ background: bg }} disabled={v === undefined}
                             aria-label={`${monthName(k)}: ${v === undefined ? "no trades" : inr(v)}`}
                             onClick={() => setSel(k)} onPointerEnter={() => v !== undefined && setSel(k)}
                             initial={{ opacity: 0, scale: 0.4 }} whileInView={{ opacity: 1, scale: 1 }} viewport={{ once: true }}
                             transition={{ delay: 0.02 * (yi * 12 + mi), duration: 0.35 }} whileHover={{ scale: 1.15 }} />
            );
          }),
        ])}
      </div>
    </Reveal>
  );
}

export default function Results({ data }) {
  return (
    <section id="results">
      <div className="wrap">
        <SectionHead eyebrow="Tested results" title={<>Four years of real option prices.<br />Every trade counted, the losers too.</>}
                     sub="Each strategy was designed on older data and then checked on years it had never seen. Here is the combined growth for one lot per trade, including the bad months." />
        <div className="res">
          <Reveal><Chart data={data} /></Reveal>
          <Reveal delay={0.1}><Years data={data} /></Reveal>
        </div>
        <Heatmap data={data} />
      </div>
    </section>
  );
}
