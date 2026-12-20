// Site settings - edit here, then `npm run build` and upload dist/.
// true inside the Momemtum Hunt Android app (its WebView adds this to the user agent)
export const IN_APP = typeof navigator !== "undefined" && /MomemtumHuntApp/.test(navigator.userAgent);

export const CONFIG = {
  dashboardUrl: "https://momemtumhunt.com/dashboard",
  email: "",      // e.g. "hello@momemtumhunt.com" - empty = not shown
  phone: "",      // e.g. "+91 98xxx xxxxx"     - empty = not shown
  whatsapp: "",   // digits only, e.g. "9198xxxxxxxx" - empty = not shown
};

export const ABOUT = {
  "Trend Pullback": "Joins the day's trend on NIFTY and SENSEX after a healthy pullback, buying the option once the move resumes.",
  "Trend Rider 15m": "15-minute breakout rules on NIFTY and SENSEX with a trailing stop that locks in profit as the move runs.",
  "Trending Expiry": "Expiry-day momentum: enters at midday when the index is trending and rides it into the close.",
  "Hero Zero": "Small, cheap out-of-the-money bets late on expiry day. Most expire; a few multiply many times.",
  "Gamma Blast": "Catches the fast gamma moves of expiry afternoons with at-the-money options and a strict exit.",
};
