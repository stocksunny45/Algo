import { useEffect, useRef, useState } from "react";
import { animate, motion, useInView, useReducedMotion } from "motion/react";

/** Counts up from 0 to `value` the first time it scrolls into view. */
export function Counter({ value, format = (v) => Math.round(v).toLocaleString("en-IN"), duration = 1.8 }) {
  const ref = useRef(null);
  const inView = useInView(ref, { once: true });
  const reduce = useReducedMotion();
  const [v, setV] = useState(reduce ? value : 0);
  useEffect(() => {
    if (!inView || reduce) { if (reduce) setV(value); return; }
    const c = animate(0, value, { duration, ease: [0.16, 1, 0.3, 1], onUpdate: setV });
    return () => c.stop();
  }, [inView, value, duration, reduce]);
  return <span ref={ref}>{format(v)}</span>;
}

/** Fades + slides its children in when scrolled into view. */
export function Reveal({ children, delay = 0, y = 28, className = "", as = "div" }) {
  const M = motion[as];
  return (
    <M className={className} initial={{ opacity: 0, y }} whileInView={{ opacity: 1, y: 0 }}
       viewport={{ once: true, margin: "-60px" }} transition={{ duration: 0.7, delay, ease: [0.16, 1, 0.3, 1] }}>
      {children}
    </M>
  );
}

export function SectionHead({ eyebrow, title, sub, center }) {
  return (
    <Reveal className={"head" + (center ? " center" : "")}>
      <div className="eyebrow">{eyebrow}</div>
      <h2>{title}</h2>
      {sub && <p className="sub">{sub}</p>}
    </Reveal>
  );
}

export function Logo({ size = 38 }) {
  const t = (d) => ({ initial: { pathLength: 0, opacity: 0 }, animate: { pathLength: 1, opacity: 1 }, transition: { duration: 0.5, delay: d, ease: "easeOut" } });
  return (
    <svg viewBox="0 0 512 512" width={size} height={size} aria-hidden="true" className="logo">
      <defs>
        <radialGradient id="mhBg" cx="35%" cy="25%" r="90%">
          <stop offset="0" stopColor="#1f1f22" /><stop offset=".6" stopColor="#121214" /><stop offset="1" stopColor="#050505" />
        </radialGradient>
        <linearGradient id="mhFire" x1="226" y1="286" x2="376" y2="136" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#ff4f1f" /><stop offset="1" stopColor="#ffb04d" />
        </linearGradient>
        <linearGradient id="mhIce" x1="190" y1="322" x2="290" y2="222" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#d4d4d8" /><stop offset="1" stopColor="#ffffff" />
        </linearGradient>
      </defs>
      <rect width="512" height="512" rx="116" fill="url(#mhBg)" stroke="rgba(255, 255, 255, 0.121)" strokeWidth="6" />
      <g transform="translate(-7 7)" fill="none" strokeLinecap="round" strokeLinejoin="round">
        <motion.path d="M150 298H214V362" stroke="#ffffff" strokeOpacity=".35" strokeWidth="32" {...t(0.2)} />
        <motion.path d="M190 222H290V322" stroke="url(#mhIce)" strokeWidth="40" {...t(0.45)} />
        <motion.path d="M226 136H376V286" stroke="url(#mhFire)" strokeWidth="50" {...t(0.7)} />
      </g>
    </svg>
  );
}
