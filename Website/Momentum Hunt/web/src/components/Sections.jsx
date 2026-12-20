import { useState } from "react";
import { AnimatePresence, motion, useMotionValue, useSpring, useTransform } from "motion/react";
import { ABOUT, CONFIG, IN_APP } from "../config";
import { inr } from "../util";
import { Counter, Logo, Reveal, SectionHead } from "./bits";

/* ---------- strategies ---------- */
function Tilt({ children, className }) {
  const x = useMotionValue(0), y = useMotionValue(0);
  const rx = useSpring(useTransform(y, [-0.5, 0.5], [7, -7]), { stiffness: 220, damping: 20 });
  const ry = useSpring(useTransform(x, [-0.5, 0.5], [-7, 7]), { stiffness: 220, damping: 20 });
  const move = (e) => {
    if (e.pointerType !== "mouse") return;
    const r = e.currentTarget.getBoundingClientRect();
    x.set((e.clientX - r.left) / r.width - 0.5); y.set((e.clientY - r.top) / r.height - 0.5);
    e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
    e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
  };
  return (
    <motion.article layout className={className} style={{ rotateX: rx, rotateY: ry, transformPerspective: 900 }}
                    onPointerMove={move} onPointerLeave={() => { x.set(0); y.set(0); }}
                    initial={{ opacity: 0, y: 30 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: 0.9 }}
                    transition={{ duration: 0.45 }}>
      {children}
    </motion.article>
  );
}

export function Strategies({ data }) {
  const [f, setF] = useState("all");
  const tabs = [["all", "All five"], ["intraday", "Index intraday"], ["expiry", "Expiry day"]];
  const list = data.strategies.filter((s) => f === "all" || s.group === f);
  return (
    <section id="strategies">
      <div className="wrap">
        <SectionHead eyebrow="The strategies" title="Five hunters. Two hunting grounds."
                     sub="Intraday trend strategies work every trading day; expiry strategies wake up on NIFTY and SENSEX expiry days, when moves are fastest." />
        <Reveal className="tabs">
          {tabs.map(([k, t]) => (
            <button key={k} className={"tab" + (f === k ? " on" : "")} onClick={() => setF(k)}>
              {f === k && <motion.i layoutId="tabbg" className="tabbg" transition={{ type: "spring", stiffness: 400, damping: 32 }} />}
              <span>{t}</span>
            </button>
          ))}
        </Reveal>
        <motion.div layout className="grid3">
          <AnimatePresence mode="popLayout">
            {list.map((s) => (
              <Tilt key={s.name} className={"strat " + s.group}>
                <div className="tag">{s.group === "intraday" ? "Index intraday" : "Expiry day"}</div>
                <h3>{s.name}</h3>
                <p>{ABOUT[s.name]}</p>
                <dl>
                  <div><dt>Net P&amp;L</dt><dd className="up"><Counter value={s.net} format={inr} duration={1.3} /></dd></div>
                  <div><dt>Trades</dt><dd>{s.n.toLocaleString("en-IN")}</dd></div>
                  <div><dt>Win rate</dt><dd>{s.win}%</dd></div>
                  <div><dt>Profit factor</dt><dd>{s.pf.toFixed(2)}</dd></div>
                  <div><dt>Worst drawdown</dt><dd className="dn">{inr(s.dd)}</dd></div>
                  <div><dt>Best trade</dt><dd className="up">{inr(s.best)}</dd></div>
                </dl>
              </Tilt>
            ))}
          </AnimatePresence>
        </motion.div>
      </div>
    </section>
  );
}

/* ---------- how it works ---------- */
const STEPS = [
  ["Keep your own broker", "Your capital stays in your own account with Zerodha, FYERS, Angel One, Upstox, Dhan and other supported brokers. We never hold your money."],
  ["Size by capital", "Lots per trade follow your capital, the same for every strategy.", ["₹1L → 2 lots", "₹2L → 4 lots", "₹8L → 8 lots"]],
  ["The algo trades", "When a setup appears, the order goes to every linked account within seconds, with the same entry, stop-loss and trailing exit for all."],
  ["Watch it live", "Open positions, live P&L, daily and monthly history on your personal dashboard and phone app. No need to log in to the broker."],
];
export function How() {
  return (
    <section id="how">
      <div className="wrap">
        <SectionHead eyebrow="How it works" title="Your money never leaves your account." />
        <div className="steps">
          <motion.div className="wire" initial={{ scaleX: 0 }} whileInView={{ scaleX: 1 }} viewport={{ once: true }} transition={{ duration: 1.6, ease: "easeInOut" }} />
          {STEPS.map(([h, p, lots], i) => (
            <Reveal className="card step" key={h} delay={0.15 * i}>
              <motion.div className="num" whileInView={{ rotate: [0, -12, 12, 0] }} viewport={{ once: true }} transition={{ delay: 0.4 + 0.15 * i }}>{i + 1}</motion.div>
              <h3>{h}</h3><p>{p}</p>
              {lots && <div className="lots">{lots.map((l) => <span key={l}>{l}</span>)}</div>}
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  );
}

/* ---------- risk ---------- */
const RISK = [
  ["🛡️", "Stop-loss on every trade", "No trade is placed without a defined exit."],
  ["📈", "Trailing stops", "Profits are locked in step by step as the move runs."],
  ["⛔", "Daily loss limit", "Each account stops taking new trades for the day once its limit is hit."],
  ["⚖️", "Capital-based sizing", "Position size follows capital, so no account is over-leveraged."],
  ["🚨", "One-tap exit", "Every open position can be closed instantly if markets turn wild."],
  ["🔒", "Private by design", "Each client sees only their own account. Logins are issued by us; passwords are stored encrypted."],
];
export function Risk() {
  return (
    <section id="risk">
      <div className="wrap">
        <SectionHead eyebrow="Risk control" title="Built to protect capital first." />
        <div className="feat">
          {RISK.map(([ic, h, p], i) => (
            <Reveal className="card f" key={h} delay={0.07 * i}>
              <motion.div className="ic" whileHover={{ scale: 1.2, rotate: -8 }}>{ic}</motion.div>
              <div><h3>{h}</h3><p>{p}</p></div>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  );
}

/* ---------- dashboards ---------- */
function Phone() {
  const bars = [40, -18, 65, 30, -10, 80, 52, 24, 90, -25, 60, 72];
  return (
    <motion.div className="phone" initial={{ opacity: 0, y: 60, rotate: 6 }} whileInView={{ opacity: 1, y: 0, rotate: -3 }}
                viewport={{ once: true }} transition={{ duration: 0.9, ease: [0.16, 1, 0.3, 1] }}>
      <motion.div animate={{ y: [0, -10, 0] }} transition={{ duration: 5, repeat: Infinity, ease: "easeInOut" }}>
        <div className="screen">
          <div className="notch" />
          <div className="ph-top"><Logo size={22} /><span>My Account</span><em>Sample view</em></div>
          <div className="ph-card"><span>Today</span><b className="up"><Counter value={7956} format={inr} /></b><small>4 trades · 2 lots</small></div>
          <div className="ph-row">
            <div className="ph-card"><span>This month</span><b className="up"><Counter value={41230} format={inr} /></b></div>
            <div className="ph-card"><span>Return</span><b className="up"><Counter value={4.1} format={(v) => v.toFixed(1) + "%"} /></b></div>
          </div>
          <div className="ph-card"><span>Daily P&amp;L</span>
            <div className="ph-bars">
              {bars.map((b, i) => (
                <motion.i key={i} className={b >= 0 ? "pos" : "neg"} initial={{ height: 0 }} whileInView={{ height: `${Math.abs(b)}%` }}
                          viewport={{ once: true }} transition={{ delay: 0.6 + i * 0.06, duration: 0.5 }} />
              ))}
            </div>
          </div>
          <div className="ph-card trades">
            <div><span>NIFTY 25800 CE</span><b className="up">+₹3,120</b></div>
            <div><span>SENSEX 84000 PE</span><b className="up">+₹4,836</b></div>
          </div>
        </div>
      </motion.div>
    </motion.div>
  );
}
export function Views() {
  return (
    <section id="views">
      <div className="wrap">
        <SectionHead eyebrow="Your dashboard" title="Every rupee. Every trade. Live." />
        <div className="views">
          <div className="vcards">
            <Reveal className="card vc">
              <div className="eyebrow sm">For clients</div><h3>Your account, live</h3>
              <ul><li>Today's P&amp;L, open and closed trades in real time</li><li>This month, since start and return on capital</li>
                <li>Daily P&amp;L chart and full trade history</li><li>Install it as an app on iPhone or Android</li></ul>
              <div className="appbtns">
                {!IN_APP && <a className="btn main" href="/download/MomemtumHunt.apk" download>
                  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M17.6 9.48l1.84-3.18a.4.4 0 0 0-.69-.4l-1.87 3.23a11.4 11.4 0 0 0-9.76 0L5.25 5.9a.4.4 0 0 0-.69.4L6.4 9.48A10.8 10.8 0 0 0 1 18h22a10.8 10.8 0 0 0-5.4-8.52zM7 15.25a1.25 1.25 0 1 1 0-2.5 1.25 1.25 0 0 1 0 2.5zm10 0a1.25 1.25 0 1 1 0-2.5 1.25 1.25 0 0 1 0 2.5z"/></svg>
                  Download Android app</a>}
              </div>
              {!IN_APP && <p className="apphint">Android: download, open the file and tap <b>Install</b> (allow "install from this source" if asked).
                iPhone: open <b>momemtumhunt.com/dashboard</b> in Safari → Share → <b>Add to Home Screen</b>.</p>}
            </Reveal>
            <Reveal className="card vc" delay={0.1}>
              <div className="eyebrow sm">Always in your control</div><h3>Transparent by design</h3>
              <ul><li>Every order is visible in your own broker app too</li><li>Your money never leaves your broker account</li>
                <li>Private login, issued to you personally</li><li>Only you see your account, nobody else's</li></ul>
              <a className="btn ghost" href="#contact">Talk to us</a>
            </Reveal>
          </div>
          <Phone />
        </div>
      </div>
    </section>
  );
}

/* ---------- faq ---------- */
export function Faq({ data }) {
  const last = new Date(data.last).toLocaleString("en-IN", { month: "short", year: "numeric" });
  const Q = [
    ["Do I have to give you my money?", "No. Your capital stays in your own broker account in your own name. Momemtum Hunt only places the strategy's orders through your broker's official API."],
    ["How much capital do I need?", "The smallest step is ₹1,00,000, which trades 2 lots. ₹2,00,000 trades 4 lots and ₹8,00,000 trades 8 lots. Everyone gets the same entries and exits; only the quantity differs."],
    ["Which brokers are supported?", "Major Indian brokers with API access, including Zerodha, FYERS, Angel One, Upstox and Dhan. Contact us to confirm yours."],
    ["How do I get a login?", "There is no public sign-up. Once you join, we create your dashboard login and send it to you."],
    ["Is there a mobile app?", "Yes. Android users can download the Momemtum Hunt app from the Dashboards section above (open the file and tap Install). On iPhone, open momemtumhunt.com/dashboard in Safari, tap Share and choose Add to Home Screen - it then opens like an app."],
    ["Can I lose money?", `Yes. Options trading is risky and there will be losing days, weeks and months. The tested results include a worst drawdown of ${inr(data.totals.dd)} for one lot. Every trade has a stop-loss and every account has a daily loss limit, but losses are part of trading.`],
    ["Are the results real?", `They are backtests: the strategy rules applied to real historical NIFTY and SENSEX option prices from Jan 2023 to ${last}, after brokerage and charges. Live results can differ because of slippage, fills and changing markets.`],
    ["Can I stop any time?", "Yes. Trading can be paused for your account at any time, and you always keep full control of your broker account."],
  ];
  const [open, setOpen] = useState(0);
  return (
    <section id="faq">
      <div className="wrap narrow">
        <SectionHead eyebrow="FAQ" title="Questions, answered." />
        {Q.map(([q, a], i) => (
          <Reveal className={"qa" + (open === i ? " open" : "")} key={q} delay={0.04 * i}>
            <button onClick={() => setOpen(open === i ? -1 : i)} aria-expanded={open === i}>
              {q}<motion.span animate={{ rotate: open === i ? 45 : 0 }}>+</motion.span>
            </button>
            <AnimatePresence initial={false}>
              {open === i && (
                <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }} exit={{ height: 0, opacity: 0 }}
                            transition={{ duration: 0.3 }} style={{ overflow: "hidden" }}>
                  <p>{a}</p>
                </motion.div>
              )}
            </AnimatePresence>
          </Reveal>
        ))}
      </div>
    </section>
  );
}

/* ---------- contact + footer ---------- */
const EMPTY = { name: "", mobile: "", email: "", city: "", address: "", capital: "", message: "", website: "", consent: false };
const CAPITAL = ["Below ₹1 lakh", "₹1 – 2 lakh", "₹2 – 8 lakh", "Above ₹8 lakh"];

function Field({ label, req, children, wide }) {
  return (
    <label className={"fld" + (wide ? " wide" : "")}>
      <span>{label}{req && <b> *</b>}</span>
      {children}
    </label>
  );
}

/** Enquiry form - sent to /api/enquiry on our own server (saved there and forwarded to Telegram). */
function EnquiryForm() {
  const [f, setF] = useState(EMPTY);
  const [state, setState] = useState("idle");      // idle | sending | done | error
  const [err, setErr] = useState("");
  const set = (k) => (e) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const submit = async (e) => {
    e.preventDefault();
    const mob = f.mobile.replace(/\D/g, "").replace(/^91(?=\d{10}$)/, "");
    if (f.name.trim().length < 2) return (setErr("Please enter your name."), setState("error"));
    if (!/^[6-9]\d{9}$/.test(mob)) return (setErr("Please enter a valid 10-digit mobile number."), setState("error"));
    if (f.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(f.email)) return (setErr("Please enter a valid email address."), setState("error"));
    if (!f.consent) return (setErr("Please tick the box so we can contact you."), setState("error"));
    setState("sending"); setErr("");
    try {
      const r = await fetch("/api/enquiry", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(f) });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok) { setState("done"); setF(EMPTY); }
      else { setErr(j.error || "Could not send - please try again."); setState("error"); }
    } catch { setErr("No connection - please try again."); setState("error"); }
  };
  return (
    <AnimatePresence mode="wait">
      {state === "done" ? (
        <motion.div key="done" className="sent" initial={{ opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }} exit={{ opacity: 0 }}>
          <motion.div className="tick" initial={{ scale: 0, rotate: -90 }} animate={{ scale: 1, rotate: 0 }} transition={{ type: "spring", stiffness: 260, damping: 16, delay: 0.1 }}>✓</motion.div>
          <h3>Thank you, we've got your details.</h3>
          <p className="mut">Our team will call you on your mobile number shortly.</p>
          <button className="btn ghost" onClick={() => setState("idle")}>Send another</button>
        </motion.div>
      ) : (
        <motion.form key="form" className="form" onSubmit={submit} noValidate initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <Field label="Full name" req><input value={f.name} onChange={set("name")} autoComplete="name" maxLength={80} placeholder="Your name" /></Field>
          <Field label="Mobile number" req><input value={f.mobile} onChange={set("mobile")} type="tel" inputMode="numeric" autoComplete="tel" maxLength={16} placeholder="10-digit mobile" /></Field>
          <Field label="Email"><input value={f.email} onChange={set("email")} type="email" autoComplete="email" maxLength={120} placeholder="you@example.com" /></Field>
          <Field label="City"><input value={f.city} onChange={set("city")} autoComplete="address-level2" maxLength={80} placeholder="e.g. Hyderabad" /></Field>
          <Field label="Address" wide><textarea value={f.address} onChange={set("address")} autoComplete="street-address" maxLength={300} rows={2} placeholder="House / street / area / PIN" /></Field>
          <Field label="Capital you plan to start with" wide>
            <select value={f.capital} onChange={set("capital")}>
              <option value="">Select</option>{CAPITAL.map((c) => <option key={c}>{c}</option>)}
            </select>
          </Field>
          <Field label="Message" wide><textarea value={f.message} onChange={set("message")} maxLength={1000} rows={3} placeholder="Anything you'd like us to know (broker, questions...)" /></Field>
          {/* hidden from people; bots fill it and get ignored */}
          <input className="hp" tabIndex={-1} autoComplete="off" value={f.website} onChange={set("website")} aria-hidden="true" />
          <label className="consent wide"><input type="checkbox" checked={f.consent} onChange={set("consent")} />
            <span>I agree to be contacted by Momemtum Hunt by phone, WhatsApp or email. My details are used only for this and never shared.</span></label>
          <AnimatePresence>{state === "error" && err && (
            <motion.p className="ferr wide" initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0, x: [0, -8, 8, -4, 4, 0] }} exit={{ opacity: 0 }}>{err}</motion.p>
          )}</AnimatePresence>
          <div className="wide fsub">
            <motion.button className="btn main" type="submit" disabled={state === "sending"} whileHover={{ y: -2 }} whileTap={{ scale: 0.97 }}>
              {state === "sending" ? "Sending…" : "Send my details"}
            </motion.button>
          </div>
        </motion.form>
      )}
    </AnimatePresence>
  );
}

export function Contact() {
  const c = CONFIG;
  return (
    <section id="contact">
      <div className="wrap">
        <Reveal className="contact">
          <motion.div className="ring" animate={{ rotate: 360 }} transition={{ duration: 40, repeat: Infinity, ease: "linear" }} aria-hidden="true" />
          <div className="eyebrow">Get started</div>
          <h2>Ready to join the hunt?</h2>
          <p className="sub">Leave your details and we'll call you to talk about your capital, your broker and the strategies that suit you.</p>
          <EnquiryForm />
          {(c.email || c.phone || c.whatsapp) && (
            <div className="cta" style={{ marginTop: 18 }}>
              {c.email && <a className="btn ghost" href={`mailto:${c.email}`}>✉ {c.email}</a>}
              {c.phone && <a className="btn ghost" href={`tel:${c.phone.replace(/\s/g, "")}`}>☎ {c.phone}</a>}
              {c.whatsapp && <a className="btn wa" href={`https://wa.me/${c.whatsapp}`} rel="noopener">WhatsApp us</a>}
            </div>
          )}
        </Reveal>
      </div>
    </section>
  );
}

export function Footer() {
  return (
    <footer>
      <div className="wrap">
        <div className="frow"><b>© {new Date().getFullYear()} Momemtum Hunt</b></div>
        <p className="disc">Investments in securities markets are subject to market risks; read all related documents carefully before investing.
          Trading in derivatives (futures and options) is highly risky and most individual traders lose money. All performance figures on this
          website are backtested on historical data, are hypothetical, and do not guarantee future results; actual results may differ due to
          slippage, brokerage, taxes and market conditions. Nothing on this website is investment advice or a recommendation to buy or sell any
          security. Consult a SEBI-registered investment adviser before investing.</p>
      </div>
    </footer>
  );
}
