const IN = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** ₹10,19,161 (Indian grouping), sign in front */
export const inr = (v) => (v < 0 ? "-₹" : "₹") + IN.format(Math.abs(Math.round(v)));

/** ₹10.2L / ₹45k - for chart axes */
export const inrShort = (v) => {
  const a = Math.abs(v), s = v < 0 ? "-₹" : "₹";
  if (a >= 1e7) return s + (a / 1e7).toFixed(2) + "Cr";
  if (a >= 1e5) return s + (a / 1e5).toFixed(a >= 1e6 ? 1 : 2) + "L";
  if (a >= 1e3) return s + Math.round(a / 1e3) + "k";
  return s + Math.round(a);
};

/** "2024-03" -> "Mar 2024" */
export const monthName = (k) => `${MON[+k.slice(5, 7) - 1]} ${k.slice(0, 4)}`;
export const MONTHS = MON;
