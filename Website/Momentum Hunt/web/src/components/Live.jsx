import { useEffect, useState } from "react";
import { inr, MONTHS } from "../util";
import { Reveal, SectionHead } from "./bits";

// Live NIFTY / SENSEX intraday calls, read from the alert bot (/api/live-calls) - updated after every exit.
const dayName = (k) => {
  const d = new Date(k + "T00:00:00");
  return `${["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getDay()]}, ${+k.slice(8, 10)} ${MONTHS[+k.slice(5, 7) - 1]} ${k.slice(0, 4)}`;
};
const px = (v) => (v == null ? "-" : "₹" + v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");

export default function Live() {
  const [days, setDays] = useState(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    let stop = false;
    const load = () => fetch("/api/live-calls", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((d) => !stop && (setDays(d.days || {}), setErr(false)))
      .catch(() => !stop && setErr(true));
    load();
    const t = setInterval(load, 60000);                 // refresh every minute during the day
    return () => { stop = true; clearInterval(t); };
  }, []);

  const keys = days ? Object.keys(days).sort().reverse() : [];
  const closed = keys.flatMap((k) => days[k].calls.filter((c) => c.pnl != null));
  const total = closed.reduce((s, c) => s + c.pnl, 0);
  const wins = closed.filter((c) => c.pnl > 0).length;

  return (
    <section id="live">
      <div className="wrap">
        <SectionHead eyebrow="Live calls" title={<>NIFTY &amp; SENSEX intraday calls.<br />As they were sent, day by day.</>}
                     sub="Every call from our Index Intraday channel - buy price, exit price and the result for 1 lot after charges. Losses are shown too." />
        {err && !days && <div className="card mut">Live calls could not be loaded right now. Please try again in a minute.</div>}
        {days && (
          <Reveal className="live-sum card">
            <div><span className="mut small">Since</span><b>{keys.length ? dayName(keys[keys.length - 1]) : "-"}</b></div>
            <div><span className="mut small">Closed calls</span><b>{closed.length}</b></div>
            <div><span className="mut small">Winners</span><b>{wins} / {closed.length}</b></div>
            <div><span className="mut small">Total for 1 lot each</span><b className={cls(total)}>{inr(total)}</b></div>
          </Reveal>
        )}
        <div className="live-days">
          {keys.map((k, i) => {
            const d = days[k];
            const dayPl = d.calls.reduce((s, c) => s + (c.pnl || 0), 0);
            return (
              <Reveal key={k} delay={Math.min(i, 4) * 0.05} className="card live-day">
                <div className="live-h">
                  <b>{dayName(k)}</b>
                  {d.calls.length ? <span className={"live-pl " + cls(dayPl)}>{inr(dayPl)}</span> : <span className="mut small">No trade</span>}
                </div>
                {d.calls.length === 0 && <p className="mut small live-note">{d.note || "No trade today"}</p>}
                {d.calls.length > 0 && (
                  <div className="live-tab">
                    <table>
                      <thead><tr><th>Call</th><th>Buy</th><th>Exit</th><th>Result (1 lot)</th></tr></thead>
                      <tbody>
                        {d.calls.map((c, j) => (
                          <tr key={j}>
                            <td><b>{c.c}</b>{c.why && <div className="mut small">{c.why}</div>}</td>
                            <td>{px(c.buy)}{c.t_in && <div className="mut small">{c.t_in}</div>}</td>
                            <td>{c.exit == null ? <span className="mut">open</span> : px(c.exit)}{c.t_out && <div className="mut small">{c.t_out}</div>}</td>
                            <td className={cls(c.pnl)}><b>{c.pnl == null ? "-" : inr(c.pnl)}</b></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Reveal>
            );
          })}
        </div>
        <p className="mut small live-foot">Paper results for 1 lot per call, after brokerage and charges. Past results do not guarantee future returns.</p>
      </div>
    </section>
  );
}
