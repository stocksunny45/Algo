import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, useScroll, useSpring } from "motion/react";
import { inr } from "../util";
import { Counter, Logo } from "./bits";
import { CONFIG, IN_APP } from "../config";

const LINKS = [["#live", "Live calls"], ["#results", "Results"], ["#strategies", "Strategies"], ["#how", "How it works"], ["#risk", "Risk control"], ["#views", "Dashboards"], ["#faq", "FAQ"]];

export function Nav() {
  const [open, setOpen] = useState(false);
  const [solid, setSolid] = useState(false);
  const openRef = useRef(false);
  openRef.current = open;
  // In-page links (#results, #faq ...): scroll ourselves. On phones the menu closing at the same moment
  // cancels the browser's own jump, so wait for the menu to close, then scroll below the fixed bar.
  useEffect(() => {
    const onClick = (e) => {
      const a = e.target.closest && e.target.closest('a[href^="#"]');
      if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey) return;
      const id = a.getAttribute("href").slice(1);
      const el = id === "top" || !id ? null : document.getElementById(id);
      if (id && id !== "top" && !el) return;
      e.preventDefault();
      const wasOpen = openRef.current;
      setOpen(false);
      const go = () => {
        const bar = document.querySelector(".nav .navin");
        const y = el ? el.getBoundingClientRect().top + window.scrollY - ((bar && bar.offsetHeight) || 64) - 8 : 0;
        const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        window.scrollTo({ top: Math.max(0, y), behavior: smooth ? "smooth" : "auto" });
        history.replaceState(null, "", id && id !== "top" ? "#" + id : location.pathname + location.search);
      };
      setTimeout(go, wasOpen ? 330 : 0);
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);
  const { scrollYProgress } = useScroll();
  const progress = useSpring(scrollYProgress, { stiffness: 120, damping: 30 });
  useEffect(() => {
    const f = () => setSolid(window.scrollY > 20);
    f(); window.addEventListener("scroll", f, { passive: true });
    return () => window.removeEventListener("scroll", f);
  }, []);
  return (
    <nav className={"nav" + (solid || open ? " solid" : "")}>
      <div className="wrap navin">
        <a className="brand" href="#top"><Logo /> Momemtum Hunt</a>
        <div className="links">{LINKS.map(([h, t]) => <a key={h} href={h}>{t}</a>)}</div>
        <div className="navr">
          {IN_APP && <a className="btn main sm" href={CONFIG.dashboardUrl}>Login</a>}
          <button className={"burger" + (open ? " x" : "")} aria-label="Menu" aria-expanded={open} onClick={() => setOpen(!open)}>
            <i /><i /><i />
          </button>
        </div>
      </div>
      <AnimatePresence>
        {open && (
          <motion.div className="mmenu" initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }} transition={{ duration: 0.3 }}>
            <div className="wrap">
              {LINKS.map(([h, t], i) => (
                <motion.a key={h} href={h}
                          initial={{ x: -20, opacity: 0 }} animate={{ x: 0, opacity: 1 }} transition={{ delay: 0.04 * i }}>{t}</motion.a>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      <motion.div className="progress" style={{ scaleX: progress }} />
    </nav>
  );
}

const WORDS1 = ["Hunt", "the", "momentum."];
const WORDS2 = ["Let", "the", "algo", "pull", "the", "trigger."];

function Candles() {
  // decorative rising candles behind the hero
  const c = Array.from({ length: 26 }, (_, i) => {
    const up = (i * 7) % 5 !== 0;
    const base = 260 - i * 7 - ((i * 37) % 23);
    const h = 22 + ((i * 53) % 40);
    return { x: 20 + i * 38, y: base - (up ? h : 0), h, up };
  });
  return (
    <svg className="candles" viewBox="0 0 1000 300" preserveAspectRatio="none" aria-hidden="true">
      {c.map((k, i) => (
        <motion.g key={i} initial={{ opacity: 0, scaleY: 0 }} animate={{ opacity: 1, scaleY: 1 }}
                  style={{ originY: 1, transformBox: "fill-box" }} transition={{ delay: 0.4 + i * 0.05, duration: 0.5 }}>
          <line x1={k.x + 8} x2={k.x + 8} y1={k.y - 10} y2={k.y + k.h + 10} stroke={k.up ? "#22e39a" : "#ff5577"} strokeWidth="2" />
          <rect x={k.x} y={k.y} width="16" height={k.h} rx="3" fill={k.up ? "#22e39a" : "#ff5577"} />
        </motion.g>
      ))}
    </svg>
  );
}

export function Hero({ data }) {
  const t = data.totals;
  const stats = [
    ["Net P&L, 1 lot", <Counter value={t.net} format={inr} />, "up"],
    ["Trades tested", <Counter value={t.n} />, ""],
    ["Win rate", <Counter value={t.win} format={(v) => v.toFixed(1) + "%"} />, ""],
    ["Profit factor", <Counter value={t.pf} format={(v) => v.toFixed(2)} />, ""],
  ];
  const last = new Date(data.last).toLocaleString("en-IN", { month: "short", year: "numeric" });
  const word = (w, i, d, cls) => (
    <motion.span key={i} className={"w " + cls} initial={{ opacity: 0, y: 40, rotateX: -60 }} animate={{ opacity: 1, y: 0, rotateX: 0 }}
                 transition={{ delay: d + i * 0.08, duration: 0.7, ease: [0.16, 1, 0.3, 1] }}>{w}&nbsp;</motion.span>
  );
  return (
    <header className="hero" id="top">
      <div className="blobs" aria-hidden="true">
        <motion.i className="b1" animate={{ x: [0, 60, -30, 0], y: [0, 40, 70, 0] }} transition={{ duration: 18, repeat: Infinity, ease: "easeInOut" }} />
        <motion.i className="b2" animate={{ x: [0, -70, 20, 0], y: [0, 50, -30, 0] }} transition={{ duration: 22, repeat: Infinity, ease: "easeInOut" }} />
        <motion.i className="b3" animate={{ x: [0, 40, -50, 0], y: [0, -40, 20, 0] }} transition={{ duration: 26, repeat: Infinity, ease: "easeInOut" }} />
      </div>
      <Candles />
      <div className="wrap herob">
        <motion.span className="pill" initial={{ opacity: 0, y: -12 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.6 }}>
          <i className="dot" />Live algos on NIFTY &amp; SENSEX options
        </motion.span>
        <h1>
          <span className="line">{WORDS1.map((w, i) => word(w, i, 0.1, ""))}</span>
          <span className="line">{WORDS2.map((w, i) => word(w, i, 0.4, "grad"))}</span>
        </h1>
        <motion.p className="lead" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1, duration: 0.8 }}>
          Momemtum Hunt runs rule-based strategies on index options and places every trade in <b>your own broker account</b>, with
          the same entry, stop-loss and trailing exit for every client. Track every rupee live on your dashboard.
        </motion.p>
        <motion.div className="cta" initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 1.2, duration: 0.6 }}>
          <motion.a className="btn main" href="#contact" whileHover={{ y: -3, scale: 1.03 }} whileTap={{ scale: 0.97 }}>Start with Momemtum Hunt</motion.a>
          <motion.a className="btn ghost" href="#results" whileHover={{ y: -3 }} whileTap={{ scale: 0.97 }}>See tested results →</motion.a>
        </motion.div>
        <div className="stats">
          {stats.map(([k, v, cls], i) => (
            <motion.div className="stat" key={k} initial={{ opacity: 0, y: 30 }} animate={{ opacity: 1, y: 0 }}
                        transition={{ delay: 1.3 + i * 0.1, duration: 0.6 }} whileHover={{ y: -6 }}>
              <span>{k}</span><b className={cls}>{v}</b>
            </motion.div>
          ))}
        </div>
        <motion.p className="note" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.8 }}>
          All five strategies combined, tested on real historical option prices, Jan 2023 to {last}, 1 lot per trade, after brokerage
          and charges. Backtested results, not a promise of future returns.
        </motion.p>
      </div>
    </header>
  );
}

const NUM = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** One index: value flashes green/red when it changes. */
function Quote({ q }) {
  const up = q.change >= 0;
  return (
    <span className="mq">
      <span className="qn">{q.name}</span>
      <motion.b key={q.last} className="qv" initial={{ color: up ? "#22e39a" : "#ff5577" }} animate={{ color: "#f4f4f5" }}
                transition={{ duration: 1.4 }}>{NUM.format(q.last)}</motion.b>
      <em className={up ? "up" : "dn"}>{up ? "▲" : "▼"} {NUM.format(Math.abs(q.change))} ({up ? "+" : ""}{q.pct.toFixed(2)}%)</em>
    </span>
  );
}

/** Live index strip - values from the bot's /market/indices (refreshed every 15 s while the page is visible). */
export function Marquee() {
  const [d, setD] = useState(null);
  useEffect(() => {
    let stop = false, timer;
    const load = async () => {
      if (document.visibilityState === "visible") {
        try {
          const r = await fetch("/market/indices", { cache: "no-store" });
          if (r.ok) { const j = await r.json(); if (!stop) setD(j); }
        } catch { /* offline - keep the last values */ }
      }
      if (!stop) timer = setTimeout(load, 15000);
    };
    load();
    const vis = () => document.visibilityState === "visible" && (clearTimeout(timer), load());
    document.addEventListener("visibilitychange", vis);
    return () => { stop = true; clearTimeout(timer); document.removeEventListener("visibilitychange", vis); };
  }, []);
  const items = d?.items || [];
  // 4 copies so the strip is always full; the track moves by exactly half its width, then repeats seamlessly
  const row = [0, 1, 2, 3].flatMap((c) => items.map((q) => <Quote key={c + q.name} q={q} />));
  return (
    <div className="ticker" aria-label="Market indices">
      <div className={"tstate" + (d?.open ? " live" : "")}>
        {d?.open ? <><i className="dot" />LIVE</> : <>CLOSED{d?.asof && <small>as of {d.asof}</small>}</>}
      </div>
      <div className="marquee">
        {items.length
          ? <div className="track" style={{ animationDuration: `${Math.max(30, items.length * 7)}s` }}>{row}</div>
          : <div className="mq empty">Market data appears here once the bot is logged in to Kite.</div>}
      </div>
    </div>
  );
}
