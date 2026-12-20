"""Client dashboard - a password-protected web page served by the bot's own web server at /dashboard.

Shows, for every client in clients.json: mode (paper / live), status, strategies and lots, today's closed P&L,
open trades with the live option price and running P&L (MTM), today's closed trades, and the loss-limit meter.
Buttons: Stop / Start a client, and Exit ALL (same as /killall in Telegram).

Set DASHBOARD_PASSWORD in .env (at least 10 characters) - without it the dashboard is switched off.
Open it through https://momemtumhunt.com/dashboard (or the ngrok https link) so the password is encrypted.
Every successful login is reported in your Telegram chat. 10 wrong passwords in 15 minutes -> logins blocked
for 15 minutes. A login lasts 12 hours (or until the bot restarts)."""
import os, re, html, time, json, hmac, secrets, asyncio, logging, datetime as dt

from aiohttp import web

import messages as M
from users import Users, check_pw, hash_pw, new_password

log = logging.getLogger("alertbot.dash")

COOKIE = "sunny_dash"
SESSION_TTL = 12 * 3600
MAX_FAILS, FAIL_WINDOW = 10, 15 * 60          # per address; 4x that from everywhere blocks all logins
PRICE_CACHE_S = 3
# public market strip on the website: index values only (no account data), one Kite call per INDEX_CACHE_S at most
INDEX_CACHE_S = 15
INDICES = [("NIFTY 50", "NSE:NIFTY 50"), ("SENSEX", "BSE:SENSEX"), ("BANK NIFTY", "NSE:NIFTY BANK"),
           ("FIN NIFTY", "NSE:NIFTY FIN SERVICE"), ("MIDCAP SELECT", "NSE:NIFTY MID SELECT"), ("BANKEX", "BSE:BANKEX"),
           ("NIFTY IT", "NSE:NIFTY IT"), ("NIFTY NEXT 50", "NSE:NIFTY NEXT 50"), ("INDIA VIX", "NSE:INDIA VIX")]


SHOW = {"INDEX_INTRADAY", "EXPIRY"}                        # dashboard shows index intraday + expiry-day calls


def _headers(resp):
    resp.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                         "X-Content-Type-Options": "nosniff",
                         "Content-Security-Policy": "default-src 'self'; manifest-src 'self'; worker-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                    "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'"})
    return resp


class Dashboard:
    def __init__(self, bot, password, users_path=None):
        self.bot, self.pw = bot, password or ""
        self.users = Users(users_path or os.path.join(bot.cfg.get("data_dir", "state"), "users.json"))
        self.sessions = {}                 # token -> (username, expiry time)
        self.fails = []                    # (time, address) of wrong passwords
        self._hist = (None, [])            # (mtime, closed client trades of all days)
        self._px = (0.0, {})               # (time, {exch:symbol -> price})
        self._bt = (None, b"")             # (mtime, backtest_results.json bytes)
        self._idx = (0.0, None)            # (time, index strip payload) for the public website
        self._idx_path = os.path.join(bot.cfg.get("data_dir", "state"), "index_strip.json")   # last values, kept overnight
        self._idx_lock = asyncio.Lock()
        self._enq_lock = asyncio.Lock()
        self._req_lock = asyncio.Lock()
        self._req_path = os.path.join(bot.cfg.get("data_dir", "state"), "client_requests.json")
        self._gw_path = os.path.join(bot.cfg.get("data_dir", "state"), "gateways.json")
        self._gw_lock = asyncio.Lock()
        self._mk = dict(movers=(0.0, None), news=(0.0, []), syms=(None, []))   # side panel caches
        self._mk_lock = asyncio.Lock()
        self._hol_path = os.path.join(bot.cfg.get("data_dir", "state"), "holidays_upstox.json")
        self._mov_path = os.path.join(bot.cfg.get("data_dir", "state"), "movers.json")

    @property
    def enabled(self):
        return len(self.pw.strip()) >= 10 or bool(self.users.reload())

    def routes(self, app):
        app.router.add_get("/dashboard", self.page)
        app.router.add_post("/dashboard/login", self.login)
        app.router.add_post("/dashboard/logout", self.logout)
        app.router.add_post("/dashboard/password", self.change_password)
        app.router.add_get("/dashboard/clientreq", self.client_requests)
        app.router.add_post("/dashboard/clientreq", self.client_requests)
        app.router.add_post("/dashboard/people", self.people)
        app.router.add_get("/dashboard/api", self.api)
        app.router.add_post("/dashboard/action", self.action)
        app.router.add_get("/dashboard/backtest", self.backtest)
        app.router.add_get("/dashboard/history", self.daily_results)
        app.router.add_get("/dashboard/market", self.market)
        app.router.add_get("/dashboard/manifest.webmanifest", self.manifest)
        app.router.add_get("/dashboard/sw.js", self.service_worker)
        app.router.add_get(r"/dashboard/{name:(icon-192|icon-512|apple-touch-icon)}.png", self.icon)
        app.router.add_get("/market/indices", self.indices)
        app.router.add_post("/api/enquiry", self.enquiry)
        app.router.add_get("/dashboard/enquiries", self.enquiries)
        app.router.add_post("/dashboard/enquiries", self.enquiries)
        app.router.add_get("/dashboard/brokers", self.brokers)
        app.router.add_post("/dashboard/brokers", self.brokers)

    # -------------------------------------------------------- public: website contact form
    ENQ_FIELDS = dict(name=80, mobile=20, email=120, city=80, address=300, capital=30, message=1000)

    async def enquiry(self, req):
        """Contact form on momemtumhunt.com: saved to <data_dir>/enquiries.jsonl (chmod 600) and sent to your Telegram.
        Limits: 3 per address per hour, 60 a day in total; hidden 'website' field catches bots."""
        ip, now = self._ip(req), time.time()
        if req.content_length and req.content_length > 8000:
            return web.json_response({"ok": False, "error": "Too long."}, status=413)
        try:
            d = await req.json()
            assert isinstance(d, dict)
        except Exception:
            return web.json_response({"ok": False, "error": "Bad request."}, status=400)
        if str(d.get("website", "")).strip():                    # honeypot: people never fill this hidden field
            return web.json_response({"ok": True})
        self._enq = [t for t in getattr(self, "_enq", []) if now - t[0] < 86400]
        if sum(1 for t, a in self._enq if a == ip and now - t < 3600) >= 3 or len(self._enq) >= 60:
            return web.json_response({"ok": False, "error": "Too many requests - please try again later."}, status=429)
        f = {k: " ".join(str(d.get(k, "")).split())[:n] for k, n in self.ENQ_FIELDS.items()}
        f["message"] = str(d.get("message", "")).strip()[:1000]
        mob = re.sub(r"[^0-9]", "", f["mobile"])
        if mob.startswith("91") and len(mob) == 12:
            mob = mob[2:]
        if len(f["name"]) < 2:
            return web.json_response({"ok": False, "error": "Please enter your name."}, status=400)
        if not re.fullmatch(r"[6-9][0-9]{9}", mob):
            return web.json_response({"ok": False, "error": "Please enter a valid 10-digit mobile number."}, status=400)
        if f["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", f["email"]):
            return web.json_response({"ok": False, "error": "Please enter a valid email address."}, status=400)
        if d.get("consent") is not True:
            return web.json_response({"ok": False, "error": "Please tick the box so we can contact you."}, status=400)
        f["mobile"] = mob
        self._enq.append((now, ip))
        rec = dict(f, id=secrets.token_hex(6), status="new", time=dt.datetime.now().isoformat(timespec="seconds"), ip=ip)
        async with self._enq_lock:
            try:
                self._enq_write(self._enq_read() + [rec])
            except OSError as ex:
                log.warning("enquiry save: %s", ex)
        e = M.escape
        lines = [f"📩 <b>New website enquiry</b> - {e(f['name'])}", f"📱 {e(mob)}"]
        lines += [f"{lbl}: {e(f[k])}" for k, lbl in (("email", "✉️ Email"), ("city", "🏙 City"),
                                                       ("address", "🏠 Address"), ("capital", "💰 Capital"), ("message", "💬 Message")) if f[k]]
        lines.append("\nSee all: Admin dashboard → Enquiries")
        await self.notify_enquiry("\n".join(lines))
        return web.json_response({"ok": True})

    # -------------------------------------------------------- enquiries: storage, Telegram, admin page
    @property
    def _enq_path(self):
        return os.path.join(self.bot.cfg.get("data_dir", "state"), "enquiries.jsonl")

    def _enq_read(self):
        out = []
        try:
            with open(self._enq_path, encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    r.setdefault("id", f"old{i}"); r.setdefault("status", "new")
                    out.append(r)
        except FileNotFoundError:
            pass
        return out

    def _enq_write(self, rows):
        tmp = self._enq_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        os.replace(tmp, self._enq_path)

    async def notify_enquiry(self, text):
        """send via the separate 'New Enquiries' bot when it is set up (/enquirybot), else via the main bot"""
        await self.notify_side("enquiry", text)

    async def notify_login(self, text):
        """logins, passwords, portfolio owner / client account messages: the separate 'Logins' bot (/loginbot)"""
        await self.notify_side("login", text)

    async def notify_side(self, kind, text):
        tok, chat = self.bot.cfg.get(f"{kind}_bot_token"), self.bot.cfg.get(f"{kind}_chat_id")
        if tok and chat:
            try:
                import aiohttp
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                    async with s.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                                      json=dict(chat_id=chat, text=text, parse_mode="HTML", disable_web_page_preview=True)) as r:
                        if r.status == 200:
                            return
                        log.warning("%s bot: HTTP %s", kind, r.status)
            except Exception as ex:
                log.warning("%s bot: %s", kind, type(ex).__name__)
        try:
            await self.bot.send(text)
        except Exception as ex:
            log.warning("%s telegram: %s", kind, ex)

    ENQ_STATUS = ("new", "contacted", "not interested")

    async def enquiries(self, req):
        u = self._user(req)
        if not u or u["role"] != "admin":
            return _headers(web.json_response({"error": "login"}, status=401 if not u else 403))
        if req.method == "POST":
            if req.headers.get("X-Dash") != "1":
                return _headers(web.json_response({"error": "login"}, status=401))
            try:
                b = await req.json()
                eid, act = str(b.get("id", "")), str(b.get("action", ""))
            except Exception:
                return _headers(web.json_response({"error": "bad request"}, status=400))
            async with self._enq_lock:
                rows = self._enq_read()
                if not any(r["id"] == eid for r in rows):
                    return _headers(web.json_response({"error": "not found"}, status=404))
                if act == "delete":
                    rows = [r for r in rows if r["id"] != eid]
                elif act in self.ENQ_STATUS:
                    for r in rows:
                        if r["id"] == eid:
                            r["status"] = act
                else:
                    return _headers(web.json_response({"error": "unknown action"}, status=400))
                self._enq_write(rows)
        rows = self._enq_read()
        keep = ("id", "status", "time") + tuple(self.ENQ_FIELDS)
        items = [{k: r.get(k, "") for k in keep} for r in reversed(rows)]
        return _headers(web.json_response({"items": items}))

    # -------------------------------------------------------- public: index values for the website's market strip
    async def indices(self, req):
        """NIFTY / SENSEX / ... last price and change vs previous close. Public and read-only: no login, no account
        data. Cached, so any number of visitors cost at most one Kite call every INDEX_CACHE_S seconds."""
        async with self._idx_lock:
            t, data = self._idx
            if time.time() - t >= INDEX_CACHE_S:
                src = self.bot.src
                if getattr(src, "logged_in", False):
                    try:
                        q = await asyncio.to_thread(src.kite.quote, [k for _, k in INDICES])
                        items = []
                        for name, k in INDICES:
                            v = q.get(k) or {}
                            last, prev = v.get("last_price"), (v.get("ohlc") or {}).get("close")
                            if last:
                                ch = (last - prev) if prev else 0.0
                                items.append(dict(name=name, last=round(float(last), 2), change=round(ch, 2),
                                                  pct=round(ch / prev * 100, 2) if prev else 0.0))
                        if items:
                            now = dt.datetime.now()
                            is_open = now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30)
                            data = dict(items=items, open=is_open, asof=now.strftime("%d %b %H:%M"))
                            try:
                                with open(self._idx_path + ".tmp", "w") as f:
                                    json.dump(data, f)
                                os.replace(self._idx_path + ".tmp", self._idx_path)
                            except OSError:
                                pass
                    except Exception as ex:
                        log.warning("index strip: %s", ex)
                if data is None:                           # not logged in to Kite (night / before /login): last known values
                    try:
                        with open(self._idx_path) as f:
                            data = json.load(f)
                    except (OSError, ValueError):
                        pass
                if data:
                    now = dt.datetime.now()
                    data = dict(data, open=bool(data.get("open")) and now.weekday() < 5
                                and dt.time(9, 15) <= now.time() <= dt.time(15, 30) and getattr(src, "logged_in", False))
                self._idx = (time.time(), data)            # also throttles retries when Kite is down
        resp = web.json_response(data or dict(items=[], open=False, asof=None))
        resp.headers.update({"Cache-Control": "public, max-age=10", "X-Content-Type-Options": "nosniff"})
        return resp

    # -------------------------------------------------------- phone app (install from Safari / Chrome)
    async def manifest(self, req):
        m = dict(name="Momemtum Hunt", short_name="Momemtum Hunt", start_url="/dashboard", scope="/dashboard",
                 display="standalone", orientation="portrait-primary", background_color="#050505", theme_color="#050505",
                 description="Live P&L dashboard",
                 icons=[dict(src="/dashboard/icon-192.png", sizes="192x192", type="image/png", purpose="any maskable"),
                        dict(src="/dashboard/icon-512.png", sizes="512x512", type="image/png", purpose="any maskable")])
        return _headers(web.json_response(m, content_type="application/manifest+json"))

    async def service_worker(self, req):
        resp = web.Response(text=SW_JS, content_type="application/javascript")
        resp.headers["Service-Worker-Allowed"] = "/dashboard"
        return _headers(resp)

    async def icon(self, req):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", req.match_info["name"] + ".png")
        if not os.path.exists(path):
            raise web.HTTPNotFound()
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    async def backtest(self, req):
        """tested results (real historical data) - backtest_results.json, made by make_backtest.py"""
        u = self._user(req)
        if not u:
            return _headers(web.json_response({"error": "login"}, status=401))
        if u["role"] == "client":
            return _headers(web.json_response({"error": "not available"}, status=403))
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest_results.json")
        try:
            mt = os.path.getmtime(path)
            if self._bt[0] != mt:
                self._bt = (mt, open(path, "rb").read())
        except OSError:
            return _headers(web.json_response({"error": "backtest_results.json not found"}, status=404))
        return _headers(web.Response(body=self._bt[1], content_type="application/json"))

    # -------------------------------------------------------- login
    ADMIN = dict(username="admin", role="admin", name="Admin")

    def _check(self, username, pw):
        """-> user dict or None"""
        u = self.users.get(username)
        if u:
            return u if not u.get("disabled") and check_pw(pw, u["password"]) else None
        if username == "admin" and len(self.pw.strip()) >= 10 and hmac.compare_digest(pw.encode(), self.pw.strip().encode()):
            return self.ADMIN
        return None

    def _user(self, req):
        """the logged-in user of this request (re-checked every time: a disabled user is logged out at once)"""
        tok = req.cookies.get(COOKIE)
        ses = self.sessions.get(tok) if tok else None
        if ses and ses[1] > time.time():
            u = self.users.get(ses[0])
            if u and not u.get("disabled"):
                return u
            if not u and ses[0] == "admin" and len(self.pw.strip()) >= 10:
                return self.ADMIN
        if tok:
            self.sessions.pop(tok, None)
        return None

    def _authed(self, req):
        return self._user(req) is not None

    def _sees(self, u, client_name, employee):
        """may user u see this client?"""
        if u["role"] == "admin":
            return True
        if u["role"] == "owner":
            return bool(employee) and employee == u["username"].lower()
        return client_name.lower() == str(u.get("client", "")).strip().lower()

    @staticmethod
    def _ip(req):
        # trust X-Forwarded-For only from the local proxy (Caddy / ngrok); its LAST entry is the one the proxy added
        # (earlier entries can be written by the visitor). Direct connections use the socket address.
        if req.remote in ("127.0.0.1", "::1"):
            fwd = req.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            if fwd:
                return fwd[:60]
        return (req.remote or "?")[:60]

    async def page(self, req):
        if not self.enabled:
            return _headers(web.Response(status=404, text="Dashboard is off. Set DASHBOARD_PASSWORD (10+ characters) in .env."))
        if not self._authed(req):
            return _headers(web.Response(text=LOGIN_HTML.replace("{{ERR}}", ""), content_type="text/html"))
        return _headers(web.Response(text=PAGE_HTML, content_type="text/html"))

    async def login(self, req):
        if not self.enabled:
            return _headers(web.Response(status=404, text="Dashboard is off."))
        now, ip = time.time(), self._ip(req)
        self.fails = [f for f in self.fails if now - f[0] < FAIL_WINDOW]
        if sum(1 for f in self.fails if f[1] == ip) >= MAX_FAILS or len(self.fails) >= 4 * MAX_FAILS:
            return _headers(web.Response(status=429, content_type="text/html",
                                         text=LOGIN_HTML.replace("{{ERR}}", "Too many wrong passwords. Try again in 15 minutes.")))
        data = await req.post()
        pw = str(data.get("password", "")).strip()          # copy-paste from Telegram can add spaces / a line break
        username = str(data.get("username", "")).strip().lower()[:40] or "admin"
        user = await asyncio.to_thread(self._check, username, pw)
        if not user:
            self.fails.append((now, ip))
            log.warning("dashboard: wrong username/password for %r from %s (typed %d characters)", username, ip, len(pw))
            await asyncio.sleep(1)
            if sum(1 for f in self.fails if f[1] == ip) == MAX_FAILS:
                await self.notify_login(f"⚠️ Dashboard: {MAX_FAILS} wrong passwords - logins blocked for 15 minutes "
                                    f"(last from {M.escape(self._ip(req))}).")
            return _headers(web.Response(status=401, content_type="text/html",
                                         text=LOGIN_HTML.replace("{{ERR}}", "Wrong username or password.")))
        tok = secrets.token_urlsafe(32)
        self.sessions = {k: v for k, v in self.sessions.items() if v[1] > now}
        self.sessions[tok] = (user["username"].lower(), now + SESSION_TTL)
        resp = web.HTTPSeeOther("/dashboard")
        https = req.secure or req.headers.get("X-Forwarded-Proto", "") == "https"
        resp.set_cookie(COOKIE, tok, max_age=SESSION_TTL, httponly=True, samesite="Strict", secure=https, path="/dashboard")
        await self.notify_login(f"\U0001F510 Dashboard login: {M.escape(user.get('name') or user['username'])} "
                            f"({ {'owner': 'portfolio owner'}.get(user['role'], user['role'])}) from {M.escape(ip)}"
                            + ("" if https else " (<b>not https</b> - use https://momemtumhunt.com/dashboard)"))
        _headers(resp)
        raise resp

    async def change_password(self, req):
        """a logged-in user (from users.json) changes their own password; other sessions of that user are logged out"""
        u = self._user(req)
        if not u or req.headers.get("X-Dash") != "1":
            return _headers(web.json_response({"error": "Please log in again."}, status=401))
        key = u["username"].lower()
        if u is self.ADMIN or not self.users.get(key):
            return _headers(web.json_response({"error": "This login's password is set on the server (.env)."}, status=403))
        now, ip = time.time(), self._ip(req)
        self.fails = [f for f in self.fails if now - f[0] < FAIL_WINDOW]
        if sum(1 for f in self.fails if f[1] == ip) >= MAX_FAILS:
            return _headers(web.json_response({"error": "Too many wrong passwords. Try again in 15 minutes."}, status=429))
        try:
            body = await req.json()
        except (json.JSONDecodeError, ValueError):
            return _headers(web.json_response({"error": "bad request"}, status=400))
        old = str(body.get("old", "")).strip()
        new = str(body.get("new", ""))
        if new != new.strip():
            return _headers(web.json_response({"error": "The new password can't start or end with a space."}, status=400))
        if not 8 <= len(new) <= 128:
            return _headers(web.json_response({"error": "The new password needs at least 8 characters."}, status=400))
        if not (any(c.isalpha() for c in new) and any(c.isdigit() for c in new)):
            return _headers(web.json_response({"error": "Use letters and at least one number."}, status=400))
        if new.lower() in (key, str(u.get("name", "")).lower()):
            return _headers(web.json_response({"error": "Don't use your username or name as the password."}, status=400))
        rec = self.users.get(key)
        if not rec or not await asyncio.to_thread(check_pw, old, rec["password"]):
            self.fails.append((now, ip))
            await asyncio.sleep(1)
            return _headers(web.json_response({"error": "Your current password is wrong."}, status=400))
        if new == old:
            return _headers(web.json_response({"error": "Choose a password different from the current one."}, status=400))
        rec["password"] = await asyncio.to_thread(hash_pw, new)
        self.users.save()
        tok = req.cookies.get(COOKIE)
        self.sessions = {k: v for k, v in self.sessions.items() if k == tok or v[0] != key}
        log.info("dashboard: %s changed their password", key)
        await self.notify_login(f"\U0001F511 Dashboard: {M.escape(u.get('name') or key)} changed their password.")
        return _headers(web.json_response({"ok": True}))

    # -------------------------------------------------------- portfolio owners add clients (admin approves)
    BROKERS = ("Zerodha", "Upstox", "Angel One", "Dhan", "FYERS", "Groww", "5paisa", "ICICI Direct", "Kotak", "Other")
    NEW_CLIENT_STRATEGIES = ["Trend Pullback", "Trend Rider 15m", "Trending Expiry", "Hero Zero", "Gamma Blast"]

    def _req_read(self):
        try:
            return json.load(open(self._req_path, encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _req_write(self, rows):
        tmp = self._req_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self._req_path)

    def _clients_raw(self):
        return json.load(open(self.bot.exec.clients_path, encoding="utf-8"))

    def _clients_write(self, raw):
        path = self.bot.exec.clients_path
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _new_client_check(self, b, rows):
        """-> (clean dict, error text)"""
        name = re.sub(r"\s+", " ", str(b.get("name", ""))).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,59}", name):
            return None, "Enter the client's full name (letters only)."
        mobile = re.sub(r"[\s-]", "", str(b.get("mobile", "")))
        if not re.fullmatch(r"\+?[0-9]{10,13}", mobile):
            return None, "Enter a valid mobile number."
        email = str(b.get("email", "")).strip()[:120]
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return None, "That email doesn't look right (or leave it empty)."
        broker = str(b.get("broker", ""))
        if broker not in self.BROKERS:
            return None, "Choose the client's broker."
        try:
            capital = round(float(b.get("capital", 0)))
            loss = 0                                     # no daily loss cap: every trade exits by its own stop-loss
        except (TypeError, ValueError):
            return None, "Capital and daily loss must be numbers."
        if not 10000 <= capital <= 100000000:
            return None, "Capital must be between Rs 10,000 and Rs 10 crore."
        try:
            taken = {str(c.get("name", "")).strip().lower() for c in self._clients_raw().get("clients", [])}
        except (OSError, ValueError):
            return None, "The client list can't be read right now - try again in a minute."
        taken |= {r["name"].lower() for r in rows if r["status"] == "pending"}
        if name.lower() in taken:
            return None, f"A client called {name} already exists - add a surname or initial."
        username = ""
        if b.get("login"):
            username, err = self._username_check(b.get("username"), rows)
            if err:
                return None, err
        return dict(name=name, mobile=mobile, email=email, broker=broker, capital=capital,
                    max_daily_loss=loss, username=username), None

    async def client_requests(self, req):
        u = self._user(req)
        if not u or u["role"] not in ("admin", "owner"):
            return _headers(web.json_response({"error": "not allowed"}, status=403))
        me = u["username"].lower()
        if req.method == "GET":
            rows = await asyncio.to_thread(self._req_read)
            if u["role"] == "owner":
                rows = [r for r in rows if r["owner"] == me]
            rows = sorted(rows, key=lambda r: (r["status"] != "pending", r["time"]), reverse=False)
            rows = [r for r in rows if r["status"] == "pending"] + \
                   sorted([r for r in rows if r["status"] != "pending"], key=lambda r: r.get("done", r["time"]), reverse=True)[:20]
            emps = {k: (x.get("name") or k) for k, x in self.users.reload().items() if x["role"] == "owner"}
            return _headers(web.json_response({"items": [dict(r, owner_name=emps.get(r["owner"], r["owner"])) for r in rows],
                                               "brokers": self.BROKERS}))
        if req.headers.get("X-Dash") != "1":
            return _headers(web.json_response({"error": "login"}, status=401))
        try:
            b = await req.json()
        except (json.JSONDecodeError, ValueError):
            return _headers(web.json_response({"error": "bad request"}, status=400))
        act = b.get("action")
        who = M.escape(u.get("name") or me)
        async with self._req_lock:
            rows = await asyncio.to_thread(self._req_read)
            if act == "add":
                if u["role"] != "owner":
                    return _headers(web.json_response({"error": "Only portfolio owners add clients here."}, status=403))
                if sum(1 for r in rows if r["owner"] == me and r["status"] == "pending") >= 20:
                    return _headers(web.json_response({"error": "20 clients are already waiting for approval."}, status=429))
                c, err = await asyncio.to_thread(self._new_client_check, b, rows)
                if err:
                    return _headers(web.json_response({"error": err}, status=400))
                pw = None
                if c["username"]:
                    pw = new_password()
                    self.users.reload()
                    self.users.users[c["username"]] = dict(username=c["username"], role="client", name=c["name"],
                                                            client=c["name"], password=await asyncio.to_thread(hash_pw, pw),
                                                            disabled=True)
                    self.users.save()
                r = dict(c, id=secrets.token_hex(6), owner=me, status="pending",
                         time=dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
                rows.append(r)
                await asyncio.to_thread(self._req_write, rows)
                log.info("dashboard: %s asked to add client %s", me, c["name"])
                await self.notify_login(f"\U0001F195 <b>New client waiting for your approval</b>\n"
                                        f"Added by {who} (portfolio owner)\n"
                                        f"Client: {M.escape(c['name'])}\nMobile: {M.escape(c['mobile'])}\n"
                                        f"Broker: {M.escape(c['broker'])}\nCapital: Rs {c['capital']:,}\n"
                                        + (f"Login requested: {M.escape(c['username'])}\n" if c["username"] else "")
                                        + "Approve or reject it in your admin dashboard.")
                return _headers(web.json_response({"ok": True, "password": pw, "username": c["username"]}))
            if act in ("approve", "reject"):
                if u["role"] != "admin":
                    return _headers(web.json_response({"error": "Only the admin approves clients."}, status=403))
                r = next((x for x in rows if x["id"] == str(b.get("id")) and x["status"] == "pending"), None)
                if not r:
                    return _headers(web.json_response({"error": "That request is not waiting any more."}, status=404))
                if act == "approve":
                    try:
                        raw = await asyncio.to_thread(self._clients_raw)
                    except (OSError, ValueError) as ex:
                        return _headers(web.json_response({"error": f"clients.json can't be read: {type(ex).__name__}"}, status=500))
                    if any(str(c.get("name", "")).strip().lower() == r["name"].lower() for c in raw.get("clients", [])):
                        return _headers(web.json_response({"error": f"A client called {r['name']} already exists."}, status=409))
                    raw.setdefault("clients", []).append(dict(
                        name=r["name"], broker=r["broker"], portfolio_owner=r["owner"], mode="paper", enabled=True,
                        capital=r["capital"], max_daily_loss=r["max_daily_loss"], host="", apikey="", product="MIS",
                        strategies=list(self.NEW_CLIENT_STRATEGIES), mobile=r["mobile"], email=r["email"],
                        added_by=r["owner"], approved=dt.datetime.now().strftime("%Y-%m-%d %H:%M")))
                    await asyncio.to_thread(self._clients_write, raw)
                    self.bot.exec.reload(force=True)
                    if r["username"]:
                        x = self.users.get(r["username"])
                        if x:
                            x["disabled"] = False
                            self.users.save()
                    msg = f"✅ {who} approved client {M.escape(r['name'])} (owner {M.escape(r['owner'])}) - paper trading starts with the next signal."
                else:
                    if r["username"] and (x := self.users.get(r["username"])) and x.get("disabled"):
                        self.users.users.pop(r["username"], None)
                        self.users.save()
                    msg = f"❌ {who} rejected client {M.escape(r['name'])} (owner {M.escape(r['owner'])})."
                r["status"] = "approved" if act == "approve" else "rejected"
                r["done"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
                await asyncio.to_thread(self._req_write, rows)
                log.info("dashboard: %s %sd client %s", me, act, r["name"])
                await self.notify_login(msg)
                problem = next((p for p in self.bot.exec.problems if r["name"] in p), "") if act == "approve" else ""
                return _headers(web.json_response({"ok": True, "problem": problem}))
        return _headers(web.json_response({"error": "unknown action"}, status=400))

    # -------------------------------------------------------- admin adds portfolio owners and clients directly
    async def send_login(self, u, pw):
        """the new login to the Logins bot: a note for the admin + a ready-to-forward message for that person"""
        import users as U
        who = M.escape(u.get("name") or u["username"])
        await self.notify_login(f"\U0001F511 <b>New login</b> for {who} ({U.ROLE_LABEL[u['role']]}).\n"
                                "Forward the next message to that person only.")
        await self.notify_login(f"<b>Momemtum Hunt - your dashboard login</b>\nHello {who},\n\n"
                                f"\U0001F310 Login: {U.LOGIN_URL}\n\U0001F464 Username: <code>{u['username']}</code>\n"
                                f"\U0001F512 Password: <code>{pw}</code>\n\n"
                                f"\U0001F4F1 Android app: {U.APP_URL} (open it, tap Login)\n"
                                "\U0001F34E iPhone: open the login link in Safari, Share, Add to Home Screen\n\n"
                                "After you log in, tap <b>Change password</b> at the top to set your own password. "
                                "Do not share your login with anyone.")

    def _username_check(self, raw, rows=()):
        username = str(raw or "").strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9._]{2,19}", username):
            return None, "Login username: 3-20 small letters / digits (. and _ allowed), starting with a letter."
        if self.users.get(username) or username == "admin" or \
                username in {r.get("username") for r in rows if r.get("status") == "pending"}:
            return None, f"The username {username} is taken - choose another."
        return username, None

    async def people(self, req):
        """admin only: {action:'add_owner', name, username} or {action:'add_client', ...client fields, owner, login, username}"""
        u = self._user(req)
        if not u or u["role"] != "admin":
            return _headers(web.json_response({"error": "Only the admin can do this."}, status=403))
        if req.headers.get("X-Dash") != "1":
            return _headers(web.json_response({"error": "login"}, status=401))
        try:
            b = await req.json()
        except (json.JSONDecodeError, ValueError):
            return _headers(web.json_response({"error": "bad request"}, status=400))
        act, me = b.get("action"), u["username"].lower()
        async with self._req_lock:
            rows = await asyncio.to_thread(self._req_read)
            if act == "add_owner":
                name = re.sub(r"\s+", " ", str(b.get("name", ""))).strip()
                if not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,59}", name):
                    return _headers(web.json_response({"error": "Enter the portfolio owner's full name (letters only)."}, status=400))
                username, err = self._username_check(b.get("username"), rows)
                if err:
                    return _headers(web.json_response({"error": err}, status=400))
                pw = new_password()
                self.users.reload()
                x = dict(username=username, role="owner", name=name, client="", password=await asyncio.to_thread(hash_pw, pw),
                         disabled=False)
                self.users.users[username] = x
                self.users.save()
                log.info("dashboard: %s added portfolio owner %s", me, username)
                await self.send_login(x, pw)
                return _headers(web.json_response({"ok": True, "username": username, "password": pw}))
            if act == "add_client":
                c, err = await asyncio.to_thread(self._new_client_check, b, rows)
                if err:
                    return _headers(web.json_response({"error": err}, status=400))
                owner = str(b.get("owner", "")).strip().lower()
                if owner and not ((o := self.users.get(owner)) and o["role"] == "owner"):
                    return _headers(web.json_response({"error": "Choose a portfolio owner from the list (or Direct)."}, status=400))
                try:
                    raw = await asyncio.to_thread(self._clients_raw)
                except (OSError, ValueError) as ex:
                    return _headers(web.json_response({"error": f"clients.json can't be read: {type(ex).__name__}"}, status=500))
                raw.setdefault("clients", []).append(dict(
                    name=c["name"], broker=c["broker"], portfolio_owner=owner, mode="paper", enabled=True,
                    capital=c["capital"], max_daily_loss=c["max_daily_loss"], host="", apikey="", product="MIS",
                    strategies=list(self.NEW_CLIENT_STRATEGIES), mobile=c["mobile"], email=c["email"],
                    added_by=me, approved=dt.datetime.now().strftime("%Y-%m-%d %H:%M")))
                await asyncio.to_thread(self._clients_write, raw)
                self.bot.exec.reload(force=True)
                pw = None
                if c["username"]:
                    pw = new_password()
                    self.users.reload()
                    x = dict(username=c["username"], role="client", name=c["name"], client=c["name"],
                             password=await asyncio.to_thread(hash_pw, pw), disabled=False)
                    self.users.users[c["username"]] = x
                    self.users.save()
                log.info("dashboard: %s added client %s (owner %s)", me, c["name"], owner or "direct")
                await self.notify_login(f"\U0001F195 <b>Client added</b> by the admin: {M.escape(c['name'])}\n"
                                        f"Portfolio owner: {M.escape(owner or 'direct')}\nBroker: {M.escape(c['broker'])}\n"
                                        f"Capital: Rs {c['capital']:,}\nPaper mode - starts with the next signal.")
                if pw:
                    await self.send_login(x, pw)
                problem = next((p for p in self.bot.exec.problems if c["name"] in p), "")
                return _headers(web.json_response({"ok": True, "username": c["username"], "password": pw, "problem": problem}))
        return _headers(web.json_response({"error": "unknown action"}, status=400))

    # -------------------------------------------------------- broker gateways (OpenAlgo), admin only
    GW_HELPER = "/usr/local/sbin/mh-gateway"

    async def _gw(self, *args, timeout=300):
        """run the root helper through sudo (only this program is allowed) -> its JSON answer"""
        try:
            p = await asyncio.create_subprocess_exec("sudo", "-n", self.GW_HELPER, *args,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            return {"ok": False, "error": "the server took too long - try again in a minute"}
        except OSError as ex:
            return {"ok": False, "error": f"helper not available ({type(ex).__name__})"}
        try:
            return json.loads(out.decode().strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": "helper failed: " + err.decode(errors="replace")[-160:]}

    def _gw_read(self):
        try:
            return json.load(open(self._gw_path, encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _gw_write(self, d):
        tmp = self._gw_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self._gw_path)

    @staticmethod
    def _slug_for(name, taken):
        base = re.sub(r"[^a-z0-9]", "", name.lower()) or "acct"
        if not base[0].isalpha():
            base = "a" + base
        base = base[:12] if len(base) >= 2 else base + "gw"
        slug, i = base, 2
        while slug in taken:
            slug, i = f"{base}{i}", i + 1
        return slug

    async def _gw_state(self):
        gl = await self._gw("list", timeout=30)
        gws = gl.get("gateways", []) if gl.get("ok") else []
        by_local = {g["local"]: g for g in gws}
        by_slug = {g["slug"]: g for g in gws}
        links = await asyncio.to_thread(self._gw_read)
        raw = await asyncio.to_thread(self._clients_raw)
        ex = self.bot.exec
        openpos = {}
        for p in ex.st.get("pos", {}).values():
            for n, h in p.get("clients", {}).items():
                openpos.setdefault(n, []).append(h.get("mode", "paper"))
        owners = {k: (x.get("name") or k) for k, x in self.users.reload().items() if x["role"] == "owner"}
        rows = []
        for c in raw.get("clients", []):
            n = str(c.get("name", ""))
            host = str(c.get("host", "")).rstrip("/")
            lk = links.get(n, {})
            rem = str(lk.get("remote", "")).rstrip("/")
            if rem and host == rem:                               # the client's own server (own static IP)
                g = dict(slug="", url=rem, local=rem, running=None, remote=True, created="")
            else:
                lg = by_slug.get(lk.get("slug"))                  # a gateway on this server made / linked for it
                g = lg if lg and lg["local"] == host else by_local.get(host)
            key = str(c.get("apikey", ""))
            rows.append(dict(name=n, owner=owners.get(c.get("portfolio_owner", ""), c.get("portfolio_owner", "")),
                             broker=c.get("broker", ""), mode=c.get("mode", "paper"), capital=c.get("capital", 0),
                             enabled=c.get("enabled", True), gateway=g, has_key=bool(key) and "PASTE" not in key,
                             test=links.get(n, {}).get("test"), open=len(openpos.get(n, []))))
        used = {r["gateway"]["slug"] for r in rows if r["gateway"] and r["gateway"].get("slug")}
        return dict(exec_mode=ex.mode, gateways=gws, free_gateways=[g for g in gws if g["slug"] not in used],
                    free_mb=gl.get("free_mb"), max=gl.get("max"), gw_error=None if gl.get("ok") else gl.get("error"),
                    rows=rows)

    async def _set_client(self, name, **fields):
        raw = await asyncio.to_thread(self._clients_raw)
        c = next((x for x in raw.get("clients", []) if str(x.get("name", "")) == name), None)
        if c is None:
            return False
        c.update(fields)
        await asyncio.to_thread(self._clients_write, raw)
        self.bot.exec.reload(force=True)
        return True

    async def brokers(self, req):
        u = self._user(req)
        if not u or u["role"] != "admin":
            return _headers(web.json_response({"error": "not allowed"}, status=403))
        if req.method == "GET":
            try:
                return _headers(web.json_response(await self._gw_state()))
            except (OSError, ValueError) as ex:
                return _headers(web.json_response({"error": f"clients.json can't be read: {type(ex).__name__}"}, status=500))
        if req.headers.get("X-Dash") != "1":
            return _headers(web.json_response({"error": "login"}, status=401))
        try:
            b = await req.json()
        except (json.JSONDecodeError, ValueError):
            return _headers(web.json_response({"error": "bad request"}, status=400))
        act, name = b.get("action"), str(b.get("client", ""))
        who = M.escape(u.get("name") or u["username"])
        err = lambda m, code=400: _headers(web.json_response({"error": m}, status=code))
        async with self._gw_lock:
            st = await self._gw_state()
            row = next((r for r in st["rows"] if r["name"] == name), None)
            if act != "restart" and not row:
                return err("No such account.", 404)
            links = await asyncio.to_thread(self._gw_read)

            if act == "create":
                if row["gateway"]:
                    return err("This account already has a gateway.")
                slug = self._slug_for(name, {g["slug"] for g in st["gateways"]})
                res = await self._gw("create", slug)
                if not res.get("ok"):
                    return err("Gateway not created: " + str(res.get("error", "?")))
                await self._set_client(name, host=res["local"], apikey="")
                links[name] = dict(slug=slug)
                await asyncio.to_thread(self._gw_write, links)
                log.info("dashboard: %s created broker gateway %s for %s", u["username"], slug, name)
                cb = res["url"] + "/zerodha/callback"
                await self.notify_login(
                    f"\U0001F510 <b>Broker gateway for {M.escape(name)}</b>\n"
                    f"Open: {res['url']}\nUsername: <code>{M.escape(res['username'])}</code>\n"
                    f"Password: <code>{M.escape(res['password'])}</code>\n\n"
                    f"Redirect URL for the broker app - Zerodha: <code>{cb}</code>\n"
                    f"Fyers: <code>{res['url']}/fyers/callback</code>\n"
                    f"Static IP: <code>191.215.51.70</code> (you and immediate family only)\n"
                    f"Change the password after the first login. This login can place real orders once the broker is connected.")
                return _headers(web.json_response({"ok": True, "url": res["url"]}))

            if act == "link":
                g = next((x for x in st["free_gateways"] if x["slug"] == str(b.get("slug", ""))), None)
                if row["gateway"] or not g:
                    return err("That gateway can't be linked to this account.")
                await self._set_client(name, host=g["local"], apikey="")
                links[name] = dict(slug=g["slug"])
                await asyncio.to_thread(self._gw_write, links)
                return _headers(web.json_response({"ok": True}))

            if act == "remote":                                   # link the client's own server (installer output)
                url = str(b.get("url", "")).strip().rstrip("/").lower()
                m = re.fullmatch(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?::\d{2,5})?", url)
                if not m:
                    return err("Paste the address the installer showed, like https://203-0-113-5.sslip.io")
                if m.group(1).endswith("momemtumhunt.com") or m.group(1).startswith("191-215-51-70."):
                    return err("That is this server, not the client's own one.")
                if row["mode"] == "live" or row["open"]:
                    return err("Switch the account to paper and wait for its open trades to close first.")
                import aiohttp
                try:
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                        async with s.get(url + "/") as r:
                            good = r.status == 200 and "openalgo" in (await r.text()).lower()
                except Exception as ex:
                    return err(f"Can't reach {url} ({type(ex).__name__}). Has the installer finished, and does the address open in Chrome?")
                if not good:
                    return err(f"{url} answers, but it is not an OpenAlgo gateway.")
                await self._set_client(name, host=url, apikey="")
                links[name] = dict(remote=url)
                await asyncio.to_thread(self._gw_write, links)
                log.info("dashboard: %s linked %s to own server %s", u["username"], name, url)
                await self.notify_login(f"\U0001F517 {who} linked <b>{M.escape(name)}</b> to its own server {M.escape(url)}")
                return _headers(web.json_response({"ok": True}))

            if act == "key":
                key = str(b.get("apikey", "")).strip()
                if not row["gateway"]:
                    return err("Create or link a gateway first.")
                if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key):
                    return err("That doesn't look like an OpenAlgo API key (copy it from the gateway's API Key page).")
                if row["mode"] == "live" and row["open"]:
                    return err("This account has open trades - change the key after they close.")
                await self._set_client(name, apikey=key)
                links.setdefault(name, {}).pop("test", None)
                await asyncio.to_thread(self._gw_write, links)
                log.info("dashboard: %s set the OpenAlgo key of %s", u["username"], name)
                return _headers(web.json_response({"ok": True}))

            if act == "test":
                if not (row["gateway"] and row["has_key"]):
                    return err("Link a gateway and save its API key first.")
                c = next(x for x in (await asyncio.to_thread(self._clients_raw))["clients"] if x.get("name") == name)
                import aiohttp
                t = dict(at=dt.datetime.now().strftime("%Y-%m-%d %H:%M"), ok=False)
                try:
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as s:
                        async with s.post(row["gateway"]["local"] + "/api/v1/funds", json={"apikey": c["apikey"]}) as r:
                            j = await r.json(content_type=None)
                    if isinstance(j, dict) and j.get("status") == "success":
                        d = j.get("data") or {}
                        t.update(ok=True, cash=d.get("availablecash"), used=d.get("utiliseddebits"))
                    else:
                        t["error"] = str((j or {}).get("message") if isinstance(j, dict) else j)[:160] or "no answer"
                except Exception as ex:
                    t["error"] = f"{type(ex).__name__}: {str(ex)[:100]}"
                links.setdefault(name, {})["test"] = t
                await asyncio.to_thread(self._gw_write, links)
                return _headers(web.json_response({"ok": True, "test": t}))

            if act == "mode":
                mode = b.get("mode")
                if mode not in ("paper", "live"):
                    return err("bad mode")
                if mode == "live":
                    t = row["test"] or {}
                    if self.bot.exec.mode != "live":
                        return err("Live trading is switched off for the whole system (EXEC_MODE on the server).")
                    if not (row["gateway"] and row["has_key"]):
                        return err("Link a gateway and save its API key first.")
                    if not (t.get("ok") and t.get("at", "")[:10] == dt.date.today().isoformat()):
                        return err("Run 'Test connection' successfully today first (log in to the broker in the gateway).")
                    if str(b.get("confirm", "")).strip().upper() != "LIVE":
                        return err("Type LIVE to confirm.")
                await self._set_client(name, mode=mode)
                prob = next((p for p in self.bot.exec.problems if name in p), "")
                if prob:
                    await self._set_client(name, mode="paper")
                    return err("Not switched: " + prob)
                log.warning("dashboard: %s switched %s to %s", u["username"], name, mode.upper())
                await self.notify_login(("\U0001F534 " if mode == "live" else "\U0001F7E2 ")
                                        + f"{who} switched <b>{M.escape(name)}</b> to <b>{mode.upper()}</b>"
                                        + (" - real orders from the next signal." if mode == "live" else
                                           " - orders are only recorded from now on (open live trades still exit live)."))
                return _headers(web.json_response({"ok": True}))

            if act == "restart":
                slug = str(b.get("slug", ""))
                if not any(g["slug"] == slug for g in st["gateways"]):
                    return err("No such gateway.", 404)
                res = await self._gw("restart", slug, timeout=60)
                return _headers(web.json_response(res if res.get("ok") else {"error": res.get("error", "?")}))
        return err("unknown action")

    async def logout(self, req):
        self.sessions.pop(req.cookies.get(COOKIE), None)
        resp = web.HTTPSeeOther("/dashboard")
        resp.del_cookie(COOKIE, path="/dashboard")
        raise resp

    # -------------------------------------------------------- data
    async def _prices(self, keys):
        """live option prices for exch:symbol keys, one Kite call, cached a few seconds"""
        t, cache = self._px
        if keys and (time.time() - t > PRICE_CACHE_S or not keys <= set(cache)):
            src = self.bot.src
            if getattr(src, "logged_in", False):
                try:
                    q = await asyncio.to_thread(src.kite.ltp, sorted(keys))
                    cache = {k: float(v["last_price"]) for k, v in q.items() if v.get("last_price") is not None}
                    self._px = (time.time(), cache)
                except Exception as ex:
                    log.warning("dashboard prices: %s", ex)
        return self._px[1]

    def _alert_positions(self):
        """every BUY alert of today plus open BTST / swing positions from earlier days, matched with its EXIT"""
        bs = self.bot.state
        evs = bs["events"]                                   # the latest session (the bot resets it on a new trading day)
        exits = {e["id"].rsplit("|exit", 1)[0] + "|entry": e for e in evs if e["kind"] == "exit"}
        rows, seen = [], set()
        older = [e for k, e in {**bs["carry"], **bs["swing"]}.items()]
        for e in [x for x in evs if x["kind"] == "entry"] + older:
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            x = exits.get(e["id"])
            buy = bs["entry_px"].get(e["id"]) or e.get("ltp") or e.get("est")
            rows.append(dict(e=e, x=x, buy=buy))
        for eid, x in exits.items():                         # bought on an earlier day, sold today (BTST / swing)
            if eid not in seen and x.get("strike") is not None:
                rows.append(dict(e=x, x=x, buy=x.get("entry_px"), earlier=True))
        return rows

    async def snapshot(self, user=None):
        user = user or self.ADMIN
        ex, bot = self.bot.exec, self.bot
        ex.reload()
        st = ex.st
        keys, pos_key = set(), {}
        for eid, p in st["pos"].items():
            es = bot.src.symbol(p["sym"])
            if es:
                pos_key[eid] = f"{es[0]}:{es[1]}"; keys.add(pos_key[eid])
        alert_rows = [r for r in self._alert_positions() if r["e"]["strategy"] in ex.known
                      and M.group(r["e"]["strategy"]) in SHOW]   # only intraday index calls
        for r in alert_rows:
            if r["x"] is None and r["e"].get("sym"):
                es = bot.src.symbol(r["e"]["sym"])
                if es:
                    r["key"] = f"{es[0]}:{es[1]}"; keys.add(r["key"])
        px = await self._prices(keys)
        strat = []
        for r in alert_rows:
            e, x, buy = r["e"], r["x"], r["buy"]
            stock = bool(e.get("stock")) or M.group(e["strategy"]).startswith("STOCK")
            if x is not None:
                now_px = x.get("ltp") or x.get("est")
                pl = x.get("pnl")
                if pl is None and buy and now_px:
                    pl = M.pnl(buy, now_px, e["lot"], e["name"] == "SENSEX", stock)
            else:
                now_px = px.get(r.get("key"))
                pl = M.pnl(buy, now_px, e["lot"], e["name"] == "SENSEX", stock) if (buy and now_px) else None
            g = M.group(e["strategy"])
            strat.append(dict(group=g, group_label=M.GROUP_LABEL.get(g, g), executed=e["strategy"] in ex.known,
                              strategy=e["strategy"], contract=M.contract(e), lot=e["lot"],
                              t_in="earlier" if r.get("earlier") else
                              e["time"].strftime("%H:%M" if e["time"].date() == dt.date.today() else "%d %b %H:%M"),
                              buy=buy, t_out=x["time"].strftime("%H:%M") if x is not None else None, now=now_px, pnl=pl,
                              open=x is None, reason=(x or {}).get("reason", "")))
        today = True                                         # exec state = latest session; it resets on a new trading day
        sd = st.get("day")
        session = "today" if (not sd or sd == dt.date.today().isoformat()) else dt.date.fromisoformat(sd).strftime("%d %b")
        names = [c["name"] for c in ex.clients]
        names += [n for p in st["pos"].values() for n in p["clients"] if n not in names]
        cfg = {c["name"]: c for c in ex.clients}
        out = []
        for n in dict.fromkeys(names):
            c = cfg.get(n)
            opn, mtm = [], 0.0
            for eid, p in st["pos"].items():
                h = p["clients"].get(n)
                if not h or M.group(p["strategy"]) not in SHOW:
                    continue
                ltp = px.get(pos_key.get(eid))
                pl = M.pnl(h["px"], ltp, h["qty"], p.get("bse", False)) if (ltp and h.get("px")) else None
                mtm += pl or 0.0
                opn.append(dict(contract=p["contract"], strategy=p["strategy"], t=p.get("t", ""), qty=h["qty"],
                                lots=h.get("lots"), buy=h.get("px"), ltp=ltp, pnl=pl, mode=h["mode"]))
            status = ("removed from clients.json" if c is None else "off in clients.json" if not c["enabled"] else
                      "stopped" if n in st["stopped"] else "loss limit hit" if n in st["locked"] else "active")
            emp = (c or {}).get("employee", "")
            if not self._sees(user, n, emp):
                continue
            out.append(dict(name=n, employee=emp, broker=(c or {}).get("broker", ""), mode=ex.client_mode(c) if c else "-",
                            status=status, capital=(c or {}).get("capital", 0), lots=(c or {}).get("auto_lots", 0),
                            strategies={s: ex.lots_for(c, s) for s in c["strategies"]} if c else {},
                            max_loss=(c or {}).get("max_daily_loss", 0), realized=st["pnl"].get(n, 0.0) if today else 0.0,
                            mtm=mtm, open=opn,
                            closed=[x for x in st.get("closed", []) if x["client"] == n
                                    and M.group(x.get("strategy", "")) in SHOW] if today else []))
        bs = bot.state
        last = bs["last_scan"]
        me = dict(role=user["role"], user=user.get("name") or user["username"], session=session,
                  can_pw=user is not self.ADMIN)
        if user["role"] == "client":                          # own account only: no strategy table, no other names
            return dict(me, now=dt.datetime.now().strftime("%d %b %H:%M:%S"), prices_live=bool(px),
                        clients=out, history=self._client_history(out[0]["name"]) if out else None)
        emps = {k: (u.get("name") or k) for k, u in self.users.reload().items() if u["role"] == "owner"}
        return dict(me, employees=emps, now=dt.datetime.now().strftime("%d %b %H:%M:%S"), mode=ex.shown_mode, groups=sorted(g for g in ex.groups if g in SHOW) or sorted(SHOW),
                    kite=bool(bot.src.logged_in and bs["token_day"] == dt.date.today()), paused=bool(bs["paused"]),
                    last_scan=last.strftime("%H:%M") if last else None, prices_live=bool(px),
                    clients=out, problems=ex.problems if user["role"] == "admin" else [], strat=strat, lot_table=ex.lot_table,
                    known=[s for s in M.GROUP_OF if s in ex.known and M.group(s) in SHOW])

    def _client_history(self, name):
        """past days / months of one client from the permanent trade history"""
        path = self.bot.exec.hist_path
        try:
            mt = os.path.getmtime(path)
        except OSError:
            mt = None
        if mt != self._hist[0]:
            self._hist = (mt, self.bot.exec.history() if mt else [])
        rows = [r for r in self._hist[1] if r.get("client") == name]
        days, months = {}, {}
        for r in rows:
            d = days.setdefault(r["day"], [0.0, 0]); d[0] += r.get("pnl") or 0.0; d[1] += 1
            m = months.setdefault(r["day"][:7], [0.0, 0]); m[0] += r.get("pnl") or 0.0; m[1] += 1
        return dict(days=[dict(day=k, pnl=v[0], n=v[1]) for k, v in sorted(days.items())],
                    months=[dict(month=k, pnl=v[0], n=v[1]) for k, v in sorted(months.items())],
                    total=sum(v[0] for v in days.values()), trades=len(rows), since=min(days) if days else None,
                    recent=rows[-40:][::-1])

    async def daily_results(self, req):
        """day-by-day results of every account this login may see (admin: all, owner: own clients), from the permanent
        trade history - it grows by itself as trades close, so it is always up to date. ?client=NAME adds that account's detail."""
        u = self._user(req)
        if not u:
            return _headers(web.json_response({"error": "login"}, status=401))
        if u["role"] not in ("admin", "owner"):
            return _headers(web.json_response({"error": "not allowed"}, status=403))
        ex = self.bot.exec
        ex.reload()
        self._client_history("")                                 # refresh the cached history file
        cfg = {c["name"]: c for c in ex.clients}
        names = [n for n, c in cfg.items() if self._sees(u, n, c.get("employee", ""))]
        seen = set(names)
        days, acc = {}, {n: dict(name=n, employee=cfg[n].get("employee", ""), capital=cfg[n].get("capital", 0),
                                 total=0.0, month=0.0, trades=0, since=None, last=0.0) for n in names}
        ym = dt.date.today().isoformat()[:7]
        for r in self._hist[1]:
            n = r.get("client")
            if n not in seen:
                continue
            pl, day = r.get("pnl") or 0.0, r.get("day", "")
            d = days.setdefault(day, dict(day=day, pnl=0.0, n=0, per={}))
            d["pnl"] += pl; d["n"] += 1; d["per"][n] = d["per"].get(n, 0.0) + pl
            a = acc[n]
            a["total"] += pl; a["trades"] += 1
            if day[:7] == ym:
                a["month"] += pl
            if not a["since"] or day < a["since"]:
                a["since"] = day
        out = dict(days=[days[k] for k in sorted(days)], accounts=list(acc.values()),
                   employees={k: (x.get("name") or k) for k, x in self.users.reload().items() if x["role"] == "owner"},
                   now=dt.datetime.now().strftime("%d %b %H:%M"))
        want = req.query.get("client", "")
        if want and want in seen:
            out["detail"] = self._client_history(want)
        return _headers(web.json_response(out))

    # -------------------------------------------------------- side panel: indices, gainers / losers, news, announcements
    NEWS_FEEDS = [("Economic Times", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
                  ("Mint", "https://www.livemint.com/rss/markets"),
                  ("Business Standard", "https://www.business-standard.com/rss/markets-106.rss")]
    UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

    async def _mk_holidays(self):
        """official exchange holidays + special sessions of the current year (Upstox public API, cached 6 h, kept on disk)"""
        t, rows = self._mk.get("hol", (0.0, None))
        if time.time() - t < 6 * 3600 and rows is not None:
            return rows
        import aiohttp
        rows = None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                             headers={"User-Agent": self.UA, "Accept": "application/json"}) as ses:
                async with ses.get("https://api.upstox.com/v2/market/holidays") as r:
                    j = await r.json(content_type=None) if r.status == 200 else {}
            data = j.get("data") if isinstance(j, dict) else None
            if isinstance(data, list) and data:
                rows = []
                for h in data:
                    d, kind = str(h.get("date", ""))[:10], h.get("holiday_type", "")
                    closed = "NSE" in (h.get("closed_exchanges") or [])
                    nse_open = [o for o in (h.get("open_exchanges") or []) if o.get("exchange") == "NSE"]
                    if kind == "TRADING_HOLIDAY" and closed:
                        rows.append(dict(d=d, k="holiday", t=str(h.get("description", "Holiday"))[:80]))
                    elif kind == "SPECIAL_TIMING" and nse_open:
                        try:
                            o = nse_open[0]
                            tz = dt.timezone(dt.timedelta(hours=5, minutes=30))
                            st = dt.datetime.fromtimestamp(o["start_time"] / 1000, tz).strftime("%H:%M")
                            en = dt.datetime.fromtimestamp(o["end_time"] / 1000, tz).strftime("%H:%M")
                            when = f" ({st}-{en})"
                        except Exception:
                            when = ""
                        rows.append(dict(d=d, k="special", t=str(h.get("description", "Special session"))[:80] + when))
                with open(self._hol_path + ".tmp", "w") as f:
                    json.dump(rows, f)
                os.replace(self._hol_path + ".tmp", self._hol_path)
        except Exception as ex:
            log.warning("market holidays: %s", ex)
        if rows is None:
            try:
                with open(self._hol_path) as f:
                    rows = json.load(f)
            except (OSError, ValueError):
                rows = []
        self._mk["hol"] = (time.time(), rows)
        return rows

    async def _mk_events(self):
        """next ~6 weeks: market holidays, special sessions, NIFTY / SENSEX weekly + monthly expiries, stock F&O expiry"""
        import engine as E
        today = dt.date.today()
        end = today + dt.timedelta(days=45)
        ev = {}
        def add(d, k, t):
            if today <= d <= end:
                ev.setdefault((d.isoformat(), k, t), None)
        hol = set(getattr(self.bot, "holidays", set()) or set())
        for h in await self._mk_holidays():
            try:
                d = dt.date.fromisoformat(h["d"])
            except (KeyError, ValueError):
                continue
            add(d, h["k"], h["t"])
            if h["k"] == "holiday":
                hol.add(d)
        years = {h["d"][:4] for h in await self._mk_holidays() if h.get("d")}
        FIXED = [(1, 26, "Republic Day"), (5, 1, "Maharashtra Day"), (8, 15, "Independence Day"), (10, 2, "Gandhi Jayanti"),
                 (12, 25, "Christmas")]                         # until the exchange list for that year is out
        for y in {today.year, end.year}:
            if str(y) not in years:
                for m_, d_, name in FIXED:
                    d = dt.date(y, m_, d_)
                    if d.weekday() < 5 and today <= d <= end:
                        hol.add(d); add(d, "holiday", name + " (expected)")
        for d in hol:
            if not any(k[0] == d.isoformat() and k[1] == "holiday" for k in ev):
                add(d, "holiday", "Market holiday")
        src_exp = getattr(self.bot.src, "expiries", {}) or {}
        rule = E.default_expiries(today, tuple(hol))
        for name in ("NIFTY", "SENSEX"):
            exps = [e for e in (src_exp.get(name) or rule[name]) if today <= e <= end]
            for e in exps:
                monthly = not any(x.month == e.month and x > e for x in (src_exp.get(name) or rule[name]))
                if monthly or (e - today).days <= 21:
                    add(e, "expiry", f"{name} {'monthly' if monthly else 'weekly'} expiry")
        try:
            import stocks
            for e in stocks.MONTHLY:
                add(e, "expiry", "Stock F&O monthly expiry")
        except Exception:
            pass
        rows = [dict(d=k[0], k=k[1], t=k[2]) for k in ev]
        order = dict(holiday=0, special=1, expiry=2)
        rows.sort(key=lambda r: (r["d"], order.get(r["k"], 3), r["t"]))
        return rows[:14]

    async def _mk_symbols(self):
        """NIFTY 200 stocks (niftyindices.com list, refreshed daily), else the F&O stocks the bot already knows"""
        day = dt.date.today().isoformat()
        if self._mk["syms"][0] == day and self._mk["syms"][1]:
            return self._mk["syms"][1]
        path = os.path.join(self.bot.cfg.get("data_dir", "state"), "nifty200.json")
        syms = []
        try:
            with open(path) as f:
                d = json.load(f)
            if d.get("day") == day:
                syms = d["syms"]
        except (OSError, ValueError, KeyError):
            d = None
        if not syms:
            import aiohttp
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12), headers={"User-Agent": self.UA}) as ses:
                    async with ses.get("https://www.niftyindices.com/IndexConstituent/ind_nifty200list.csv") as r:
                        txt = await r.text() if r.status == 200 else ""
                for line in txt.splitlines()[1:]:
                    parts = line.split(",")
                    if len(parts) >= 4 and re.fullmatch(r"[A-Z0-9&\-]{1,20}", parts[2].strip()):
                        syms.append(parts[2].strip())
                if len(syms) > 50:
                    with open(path + ".tmp", "w") as f:
                        json.dump(dict(day=day, syms=syms), f)
                    os.replace(path + ".tmp", path)
            except Exception as ex:
                log.warning("market: nifty200 list: %s", ex)
            if len(syms) < 50 and d and d.get("syms"):
                syms = d["syms"]                                  # yesterday's list
        if len(syms) < 50:
            try:
                import stocks
                syms = sorted(stocks.UNIVERSE.get("lots", {}))
            except Exception:
                syms = []
        self._mk["syms"] = (day, syms)
        return syms

    @staticmethod
    def _mov_pack(rows, **extra):
        rows.sort(key=lambda r: r["c"])
        return dict(gainers=rows[::-1][:8], losers=rows[:8], n=len(rows), adv=sum(r["c"] > 0 for r in rows),
                    dec=sum(r["c"] < 0 for r in rows), **extra)

    async def _mk_bhav_movers(self):
        """last trading day's closing gainers / losers from NSE's daily bhavcopy (no Kite login needed), cached per day"""
        now = dt.datetime.now()
        key = now.date().isoformat() + ("pm" if now.time() >= dt.time(18, 30) else "am")
        t, data = self._mk.get("bhav", (None, None))
        if t == key and data:
            return data
        path = os.path.join(self.bot.cfg.get("data_dir", "state"), "movers_bhav.json")
        try:
            with open(path) as f:
                saved = json.load(f)
            if saved.get("key") == key and saved.get("data"):
                self._mk["bhav"] = (key, saved["data"])
                return saved["data"]
        except (OSError, ValueError):
            saved = {}
        syms = set(await self._mk_symbols())
        hol = set(getattr(self.bot, "holidays", set()) or set())
        d = now.date() if now.time() >= dt.time(18, 30) else now.date() - dt.timedelta(days=1)
        import aiohttp
        data = None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers={"User-Agent": self.UA}) as ses:
                for _ in range(10):
                    while d.weekday() >= 5 or d in hol:
                        d -= dt.timedelta(days=1)
                    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv"
                    async with ses.get(url) as r:
                        txt = await r.text() if r.status == 200 else ""
                    rows = []
                    for line in txt.splitlines()[1:]:
                        f = [x.strip() for x in line.split(",")]
                        if len(f) >= 9 and f[1] == "EQ" and f[0] in syms:
                            try:
                                prev, close = float(f[3]), float(f[8])
                            except ValueError:
                                continue
                            if prev > 0 and close > 0:
                                rows.append(dict(s=f[0], p=round(close, 2), c=round((close - prev) / prev * 100, 2)))
                    if len(rows) >= 50:
                        data = self._mov_pack(rows, src="close", asof=d.strftime("%d %b"), day=d.isoformat())
                        break
                    d -= dt.timedelta(days=1)
        except Exception as ex:
            log.warning("market movers (bhavcopy): %s", ex)
        if data:
            with open(path + ".tmp", "w") as f:
                json.dump(dict(key=key, data=data), f)
            os.replace(path + ".tmp", path)
        else:
            data = saved.get("data")                              # last good list
        self._mk["bhav"] = (key, data)
        return data

    async def _mk_movers(self):
        t, data = self._mk["movers"]
        if time.time() - t < 60 and data:
            return data
        src, now = self.bot.src, dt.datetime.now()
        hol = set(getattr(self.bot, "holidays", set()) or set())
        live_time = now.weekday() < 5 and now.date() not in hol and now.time() >= dt.time(9, 15)
        data = None
        if getattr(src, "logged_in", False) and live_time:
            syms = await self._mk_symbols()
            try:
                keys = ["NSE:" + x for x in syms][:480]
                q = await asyncio.to_thread(src.kite.quote, keys) if keys else {}
                rows = []
                for k, v in q.items():
                    last, prev = v.get("last_price"), (v.get("ohlc") or {}).get("close")
                    if last and prev:
                        rows.append(dict(s=k.split(":", 1)[1], p=round(float(last), 2), c=round((last - prev) / prev * 100, 2)))
                if len(rows) >= 10:
                    data = self._mov_pack(rows, src="live", asof=now.strftime("%d %b %H:%M"))
            except Exception as ex:
                log.warning("market movers: %s", ex)
        if not data:                                              # not logged in yet / before 9:15 / holiday
            data = await self._mk_bhav_movers()
        self._mk["movers"] = (time.time(), data)
        return data

    async def _mk_news(self):
        t, items = self._mk["news"]
        if time.time() - t < 300 and items:
            return items
        import aiohttp, xml.etree.ElementTree as ET
        from email.utils import parsedate_to_datetime
        out = []
        async def one(ses, name, url):
            try:
                async with ses.get(url) as r:
                    if r.status != 200:
                        return
                    raw = await r.read()
                if len(raw) > 2_000_000 or b"<!ENTITY" in raw[:4000]:
                    return
                root = ET.fromstring(raw)
                for it in root.iter("item"):
                    title = html.unescape(re.sub(r"<[^>]+>", "", (it.findtext("title") or ""))).strip()
                    link = (it.findtext("link") or "").strip()
                    if not title or not re.match(r"https://[a-z0-9.-]+/", link):
                        continue
                    try:
                        ts = parsedate_to_datetime(it.findtext("pubDate") or "").timestamp()
                    except (TypeError, ValueError):
                        ts = 0
                    out.append(dict(t=title[:220], u=link[:500], src=name, ts=ts))
            except Exception as ex:
                log.warning("market news %s: %s", name, ex)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), headers={"User-Agent": self.UA}) as ses:
            await asyncio.gather(*[one(ses, n, u) for n, u in self.NEWS_FEEDS])
        if out:
            seen, items = set(), []
            for x in sorted(out, key=lambda x: -x["ts"]):
                k = re.sub(r"\W+", "", x["t"].lower())[:60]
                if k not in seen:
                    seen.add(k); items.append(x)
            items = items[:25]
        self._mk["news"] = (time.time(), items)
        return items

    async def market(self, req):
        u = self._user(req)
        if not u:
            return _headers(web.json_response({"error": "login"}, status=401))
        if req.method != "GET":
            return _headers(web.json_response({"error": "not allowed"}, status=405))
        async with self._mk_lock:
            movers = await self._mk_movers()
            news = await self._mk_news()
            events = await self._mk_events()
        try:
            idx = json.loads((await self.indices(req)).body)
        except Exception:
            idx = None
        return _headers(web.json_response(dict(indices=idx, movers=movers, news=news, events=events,
                                               today=dt.date.today().isoformat(), now=time.time())))

    async def api(self, req):
        u = self._user(req)
        if not u:
            return _headers(web.json_response({"error": "login"}, status=401))
        d = await self.snapshot(u)
        if u["role"] == "admin":
            d["enq_new"] = sum(1 for r in self._enq_read() if r.get("status") == "new")
        return _headers(web.json_response(d))

    async def action(self, req):
        u = self._user(req)
        if not u or req.headers.get("X-Dash") != "1":
            return _headers(web.json_response({"error": "login"}, status=401))
        try:
            body = await req.json()
        except (json.JSONDecodeError, ValueError):
            return _headers(web.json_response({"error": "bad request"}, status=400))
        act, name = body.get("action"), str(body.get("client", ""))
        ex = self.bot.exec
        who = M.escape(u.get("name") or u["username"])
        if act in ("stop", "start"):
            c = ex.client(name)
            if u["role"] == "client" or not c or not self._sees(u, c["name"], c.get("employee", "")):
                return _headers(web.json_response({"error": "not allowed"}, status=403))
            msg = ex.set_stopped(name, act == "stop")
            await self.notify_login(f"\U0001F5A5 Dashboard ({who}): {msg}")
        elif act == "killall":
            if u["role"] != "admin":
                return _headers(web.json_response({"error": "not allowed"}, status=403))
            msg = await ex.kill_all(self.bot._price_of)
            await self.bot.send("\U0001F5A5 Dashboard: Exit ALL\n" + msg)
        else:
            return _headers(web.json_response({"error": "unknown action"}, status=400))
        text = html.unescape(re.sub(r"<[^>]+>", "", msg))
        return _headers(web.json_response({"ok": True, "message": text}))


# ------------------------------------------------------------------ pages
SW_JS = """// Momemtum Hunt app: account data is never stored on the phone - only an offline notice.
const OFF = '<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><body style="margin:0;background:#050505;' +
  'color:#f4f4f5;font:16px system-ui;display:grid;place-items:center;height:100vh;text-align:center"><div><div style="font-size:42px">&#9728;</div>' +
  '<b>No internet connection</b><p style="color:#97a3c7">Momemtum Hunt needs the internet for live P&amp;L.<br>Pull down or reopen to try again.</p></div>';
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith(fetch(e.request).catch(() => new Response(OFF, {headers: {'Content-Type': 'text/html'}})));
});
"""

_STYLE = """
:root{--bg:#050505;--card:#101012;--line:rgba(255,255,255,.08);--txt:#f4f4f5;--mut:#9a9aa3;
--up:#2ee59d;--dn:#ff4d5e;--acc:#ff5b1f;--acc2:#ff8a3d;--warn:#ffb547}
*{box-sizing:border-box}
html{background-color:#050505;color:#f4f4f5;color-scheme:dark;-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;color:#f4f4f5;font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif;
background:radial-gradient(900px 560px at 0% -12%,rgba(255,91,31,.20),transparent 62%),
radial-gradient(700px 520px at 100% 0%,rgba(255,138,61,.10),transparent 60%);background-repeat:no-repeat;background-color:#050505}
#bgfx{position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:0;pointer-events:none;
-webkit-mask-image:linear-gradient(180deg,#000 0,rgba(0,0,0,.75) 55%,#000 100%);mask-image:linear-gradient(180deg,#000 0,rgba(0,0,0,.75) 55%,#000 100%)}
.wrap{position:relative;z-index:1;max-width:1200px;margin:0 auto;padding:18px 16px 40px;padding-top:max(18px,env(safe-area-inset-top));
padding-left:max(16px,env(safe-area-inset-left));padding-right:max(16px,env(safe-area-inset-right));padding-bottom:max(40px,env(safe-area-inset-bottom))}
h1{font-size:22px;margin:0;font-weight:800;letter-spacing:.2px;display:flex;align-items:center;gap:10px}
h2{font-size:16px;margin:0;font-weight:700}
.logo{display:inline-grid;place-items:center;width:38px;height:38px;border-radius:12px;overflow:hidden;background:#111;
box-shadow:0 6px 22px rgba(255,91,31,.40);font-size:20px}
.grad{color:#ff5b1f;text-shadow:0 0 24px rgba(255,91,31,.35)}
.scroll{overflow-x:auto}.mut{color:#9a9aa3}.up{color:#2ee59d}.dn{color:#ff4d5e}
.top{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.btn{border:1px solid rgba(255,255,255,.14);border-radius:999px;padding:8px 16px;font-weight:700;cursor:pointer;
background:rgba(255,255,255,.03);color:#f4f4f5;transition:.15s;font-family:inherit}
.btn:hover{border-color:rgba(255,91,31,.6);background:rgba(255,91,31,.08);transform:translateY(-1px)}
.btn.on{background:linear-gradient(135deg,#ff5b1f,#ff8a3d);color:#fff;border-color:transparent;box-shadow:0 6px 22px rgba(255,91,31,.38)}
.btn.red{background:transparent;color:#ff9b6e;border:1px solid rgba(255,91,31,.7);box-shadow:0 0 18px rgba(255,91,31,.18) inset}
.btn.red:hover{background:linear-gradient(135deg,#ff3d1f,#ff6a2a);color:#fff}
.btn.small{padding:5px 12px;font-size:12px}
.btn:disabled{opacity:.45;cursor:not-allowed;transform:none}
#brk input,#brk select{background:rgba(255,255,255,.04);color:#f4f4f5;border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:5px 9px;font:inherit;font-size:13px}
#brk .erow{align-items:center;flex-wrap:wrap}#brk .erow .k{min-width:90px}#brk code{background:rgba(255,91,31,.10);color:#ffb08a;padding:1px 5px;border-radius:5px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));margin:14px 0}
.pwbg{position:fixed;inset:0;background:rgba(0,0,0,.78);z-index:50;display:flex;align-items:center;justify-content:center;padding:16px}
.pwcard{width:100%;max-width:380px}
.card{background:linear-gradient(180deg,rgba(22,22,25,.80),rgba(12,12,14,.86));border:1px solid rgba(255,255,255,.08);border-radius:18px;padding:14px 16px;
box-shadow:0 12px 34px rgba(0,0,0,.45);position:relative}
.grid>.card{overflow:hidden;transition:.2s}.grid>.card:hover{transform:translateY(-2px);border-color:rgba(255,91,31,.35)}
.grid>.card::before{content:"";position:absolute;left:0;top:0;height:2px;width:55%;background:linear-gradient(90deg,#ff5b1f,transparent)}
.grid>.card::after{content:"";position:absolute;right:-40px;top:-40px;width:120px;height:120px;border-radius:50%;
background:#ff5b1f;opacity:.09;filter:blur(18px)}
.k{font-size:11px;color:#9a9aa3;text-transform:uppercase;letter-spacing:1.1px;font-weight:600}
.v{font-size:24px;font-weight:800;margin-top:4px;font-variant-numeric:tabular-nums;font-family:Consolas,"SF Mono",Menlo,"Segoe UI",monospace;letter-spacing:-.3px}
.v{white-space:nowrap}@media (max-width:900px){.v{font-size:20px}.grid{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}}
.clients{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr))}
.ccard .v{font-size:20px;white-space:nowrap}
.ccard{overflow:hidden}.ccard::before{content:"";position:absolute;left:0;top:0;height:3px;width:60%;background:linear-gradient(90deg,#ff5b1f,transparent)}
.ccard.s-active::before{background:linear-gradient(90deg,#ff5b1f,#ff8a3d 40%,transparent)}.ccard.s-loss::before{background:linear-gradient(90deg,#ff4d5e,transparent)}
.ccard.s-stopped::before{background:linear-gradient(90deg,#6b6b73,transparent)}
.avatar{display:inline-grid;place-items:center;width:34px;height:34px;border-radius:11px;font-weight:800;color:#fff;
margin-right:10px;vertical-align:middle;font-size:13px;box-shadow:0 4px 14px rgba(255,91,31,.25)}
.badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 9px;border-radius:999px;margin-left:6px;
background:rgba(255,255,255,.05);color:#d4d4d8;border:1px solid rgba(255,255,255,.16)}
.badge.paper{background:rgba(255,138,61,.10);color:#ffb08a;border-color:rgba(255,138,61,.4)}
.badge.live{color:#fff;background:linear-gradient(135deg,#ff3d1f,#ff8a3d);border:0;box-shadow:0 0 14px rgba(255,91,31,.5)}
.st{white-space:nowrap;font-size:11px;font-weight:700;padding:3px 10px;border-radius:999px;text-transform:uppercase;letter-spacing:.6px}
.st.active{color:#2ee59d;background:rgba(46,229,157,.10)}.st.stopped,.st.loss{color:#ffb547;background:rgba(255,181,71,.10)}
table{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:8px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:8px 7px;border-bottom:1px solid rgba(255,255,255,.06)}
th{color:#9a9aa3;font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.8px;border-bottom-color:rgba(255,255,255,.10)}
tbody tr,table tr{transition:background .15s}table tr:hover td{background:rgba(255,91,31,.06)}
td.n,th.n{text-align:right;white-space:nowrap}td.n{font-family:Consolas,"SF Mono",Menlo,monospace}td.up,td.dn{font-weight:700}
tr.grp td{color:#fff;font-weight:800;padding-top:14px;font-size:12px;letter-spacing:.6px;text-transform:uppercase;
background:linear-gradient(90deg,rgba(255,91,31,.22),transparent 70%)!important;border-left:3px solid #ff5b1f}
tr.sub td{font-weight:800;border-bottom:2px solid rgba(255,91,31,.35);background:rgba(255,255,255,.02)}
.tag{font-size:10px;padding:1px 6px;border-radius:6px;background:rgba(255,255,255,.08);color:#9a9aa3}
.bar{height:8px;background:rgba(255,255,255,.07);border-radius:999px;overflow:hidden;margin-top:5px}
.bar i{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,#2ee59d,#ffb547,#ff4d5e)}
.row{display:flex;justify-content:space-between;gap:8px;margin-top:8px;align-items:center}
.warn{background:rgba(255,91,31,.08);border:1px solid rgba(255,91,31,.35);color:#ffc4a3;border-radius:12px;padding:9px 12px;margin:8px 0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:middle;box-shadow:0 0 10px currentColor}
.tabs{display:inline-flex;gap:4px;margin:18px 0 6px;padding:5px;border-radius:999px;background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.08)}
.ecount{display:inline-block;min-width:18px;padding:1px 6px;margin-left:4px;border-radius:999px;background:#ff4d5e;color:#fff;font-size:11px;line-height:16px;text-align:center}
.ebtns{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}.ebtns a{text-decoration:none}
.erow{display:flex;gap:10px;margin-top:6px;font-size:14px}.erow .k{min-width:70px;margin:0}.erow span:last-child{white-space:pre-wrap;word-break:break-word}
#efil .btn{margin:2px}
details.own{margin-top:10px}details.own>summary{list-style:none;cursor:pointer}details.own>summary::-webkit-details-marker{display:none}
.orow{display:flex;justify-content:space-between;align-items:center;gap:10px}.orow .chev{transition:transform .2s;color:#ff8a3d;margin-right:8px;display:inline-block}
details.own[open] .chev{transform:rotate(90deg)}details.own[open]{border-color:rgba(255,91,31,.3)}
.tabs{max-width:100%;overflow-x:auto}
.tab{white-space:nowrap;border:0;background:none;color:#9a9aa3;font-weight:700;font-size:14px;padding:8px 18px;cursor:pointer;border-radius:999px;transition:.15s;font-family:inherit}
.tab:hover{color:#f4f4f5}.tab.on{background:linear-gradient(135deg,#ff5b1f,#ff8a3d);color:#fff;box-shadow:0 4px 18px rgba(255,91,31,.4)}
.filters{display:flex;flex-wrap:wrap;gap:10px 24px;margin:14px 0 0;align-items:center}.filters .btn{margin:2px 2px}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:#9a9aa3;margin-top:6px}
.legend i{display:inline-block;width:14px;height:4px;border-radius:2px;margin-right:6px;vertical-align:middle}
select{background:rgba(255,255,255,.04);color:#f4f4f5;border:1px solid rgba(255,255,255,.14);border-radius:999px;padding:6px 12px;font-family:inherit}
select option{background:#141416}
svg text{fill:#9a9aa3;font-size:11px}
input{width:100%;padding:11px 14px;border-radius:12px;border:1px solid rgba(255,255,255,.12);background:rgba(255,255,255,.04);color:#f4f4f5;font-size:15px;font-family:inherit}
input:focus{outline:2px solid rgba(255,91,31,.55);border-color:transparent}
a{color:#ff8a3d}
.wrap.layout{max-width:none;margin:0;width:100%;padding-right:max(10px,env(safe-area-inset-right))}
#side{margin-top:22px;display:grid;gap:12px;align-content:start;align-items:start;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))}
@media (min-width:1280px){.wrap.layout{display:grid;grid-template-columns:minmax(0,1fr) clamp(380px,36vw,900px);gap:20px;align-items:start}
#side{margin-top:0;position:sticky;top:12px;max-height:calc(100vh - 24px);overflow-y:auto;scrollbar-width:thin;padding-right:2px}}
@media (min-width:1280px) and (max-width:1500px){.wrap.layout{grid-template-columns:minmax(0,1fr) 360px}}
#side .card{padding:12px 14px}
.wrap.layout>.hdr{grid-column:1/-1;margin-bottom:4px;padding-bottom:12px;border-bottom:1px solid rgba(255,255,255,.07)}
.wrap.layout>.tabs{grid-column:1/-1;display:flex;width:100%;margin:6px 0 10px}
@media (min-width:1280px){#live>#reqs+.top,#dr>.top:first-child,#own>.top:first-child,#cls>.top:first-child,#enq>.top:first-child,#brk>.top:first-child,#bt>.top:first-child{margin-top:0!important}
#side>.card:first-child,#side>.card:nth-child(2){margin-top:0}}
.wrap.layout>.hdr>div:last-child{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;margin-left:auto}
.mrow{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid rgba(255,255,255,.05);font-size:13px}
.mrow:last-child{border:0}.mrow b{font-weight:700}.mrow .n{font-family:Consolas,"SF Mono",Menlo,monospace;text-align:right;white-space:nowrap}
.chg{display:inline-block;min-width:62px;text-align:right;padding:1px 7px;border-radius:7px;font-weight:700;font-family:Consolas,"SF Mono",Menlo,monospace;font-size:12px}
.chg.up{background:rgba(12,128,72,.25);color:#2ee59d}.chg.dn{background:rgba(170,22,44,.28);color:#ff6b7a}
.mbar{height:3px;border-radius:3px;margin-top:3px;background:rgba(255,255,255,.06);overflow:hidden}.mbar i{display:block;height:100%}
.new{display:inline-block;font-size:9.5px;font-weight:800;letter-spacing:.8px;padding:1px 6px;border-radius:5px;background:#ff5b1f;color:#fff;margin-right:6px;vertical-align:1px;box-shadow:0 0 10px rgba(255,91,31,.6)}
.news a{display:block;color:#f4f4f5;text-decoration:none;font-size:13px;line-height:1.4;padding:8px 0;border-bottom:1px solid rgba(255,255,255,.05)}
.news a:hover{color:#ff8a3d}.news a:last-child{border:0}.news small{display:block;color:#9a9aa3;font-size:11px;margin-top:2px}
.ev{display:flex;gap:10px;align-items:center;padding:7px 0;border-bottom:1px solid rgba(255,255,255,.05);font-size:13px}.ev:last-child{border:0}
.evd{flex:none;width:46px;text-align:center;border-radius:9px;padding:3px 0;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.08);line-height:1.15}
.evd b{display:block;font-size:16px;font-family:Consolas,"SF Mono",Menlo,monospace}.evd small{font-size:10px;color:#9a9aa3;text-transform:uppercase;letter-spacing:.6px}
.ev.holiday .evd{border-color:rgba(170,22,44,.6);background:rgba(170,22,44,.18)}.ev.expiry .evd{border-color:rgba(255,91,31,.5);background:rgba(255,91,31,.10)}
.ev.special .evd{border-color:rgba(12,128,72,.6);background:rgba(12,128,72,.18)}
.evt{font-size:9.5px;font-weight:800;letter-spacing:.7px;padding:1px 6px;border-radius:5px;margin-right:6px;vertical-align:1px}
.ev.holiday .evt{background:#aa162c;color:#fff}.ev.expiry .evt{background:rgba(255,91,31,.85);color:#fff}.ev.special .evt{background:#0c8048;color:#fff}
.ev .when{display:block;color:#9a9aa3;font-size:11px;margin-top:1px}.ev .soon{color:#ff8a3d;font-weight:700}
.stabs{display:flex;gap:4px;margin-top:6px}.stabs .btn{flex:1}
::selection{background:rgba(255,91,31,.35)}
"""

LOGIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="dark"><meta name="theme-color" content="#050505"><link rel="manifest" href="/dashboard/manifest.webmanifest"><link rel="apple-touch-icon" href="/dashboard/apple-touch-icon.png"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><meta name="apple-mobile-web-app-title" content="Momemtum Hunt">
<title>Momemtum Hunt - Dashboard</title><style>""" + _STYLE + """</style></head><body><canvas id="bgfx" aria-hidden="true"></canvas><script>(function(){ var cv=document.getElementById("bgfx");if(!cv||!cv.getContext)return; var cx=cv.getContext("2d"),W=0,H=0,R=1,cells=[],lines=[],C=[],CW=16,N=22,off=0,t=0,last=0,price=25750,ema=null; var still=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches; function rnd(a,b){return a+Math.random()*(b-a)} function num(){return (Math.random()*100).toFixed(2)} function tick(){price+=rnd(-1,1)*9+(25750-price)*.002;return price} function newCandle(){var o=C.length?C[C.length-1].c:price;return {o:o,c:o,h:o,l:o}} function size(){R=Math.min(window.devicePixelRatio||1,1.5);W=innerWidth;H=innerHeight;   cv.width=Math.round(W*R);cv.height=Math.round(H*R);cv.style.width=W+"px";cv.style.height=H+"px";cx.setTransform(R,0,0,R,0,0);   var cw=W<600?54:62;cells=[];for(var y=14;y<H;y+=18)for(var x=4;x<W;x+=cw)cells.push({x:x,y:y,v:num(),a:rnd(.10,.18),f:0});   CW=W<600?12:16;var need=Math.ceil(W/CW)+3;   while(C.length<need){var k=newCandle();for(var i=0;i<N;i++){tick();k.c=price;k.h=Math.max(k.h,price);k.l=Math.min(k.l,price)}C.push(k)}   while(C.length>need)C.shift();   lines=[];for(var m=0;m<2;m++){var pts=[],v=0;for(var q=0;q<=W/6+2;q++){v+=rnd(-1,1)*6;v*=.97;pts.push(v)}lines.push({base:H*(.16+.1*m),pts:pts,step:6,off:0,sp:rnd(1,1.6),a:.20+.06*m})} } function draw(){cx.clearRect(0,0,W,H);   cx.font="11px Consolas, Menlo, monospace";cx.textBaseline="top";   for(var i=0;i<cells.length;i++){var c=cells[i];if(c.f>0)c.f-=.04;     cx.fillStyle=c.f>0?"rgba(255,138,61,"+(c.a+c.f*.45).toFixed(3)+")":"rgba(255,255,255,"+c.a+")";cx.fillText(c.v,c.x,c.y)}   for(var m=0;m<lines.length;m++){var L=lines[m];cx.beginPath();     for(var k=0;k<L.pts.length;k++){var LX=k*L.step-L.off,LY=L.base+L.pts[k]*H*.0015;if(k)cx.lineTo(LX,LY);else cx.moveTo(LX,LY)}     cx.strokeStyle="rgba(255,91,31,"+L.a+")";cx.lineWidth=1.4;cx.stroke()}   var lo=1e9,hi=-1e9;for(var j=0;j<C.length;j++){lo=Math.min(lo,C[j].l);hi=Math.max(hi,C[j].h)}   var pad=(hi-lo)*.08+1,top=H*.34,bot=H*.92;lo-=pad;hi+=pad;   function Y(v){return bot-(v-lo)/(hi-lo)*(bot-top)}   cx.strokeStyle="rgba(255,255,255,.05)";cx.lineWidth=1;   for(var g=0;g<=4;g++){var gy=top+(bot-top)*g/4;cx.beginPath();cx.moveTo(0,gy);cx.lineTo(W,gy);cx.stroke()}   var e=null;   for(var j=0;j<C.length;j++){var d=C[j],x=j*CW-off,up=d.c>=d.o,liveC=j===C.length-1,al=liveC?.95:.62;     var col=up?"12,128,72":"170,22,44";var by=Y(Math.max(d.o,d.c)),bb=Math.max(by+1.5,Y(Math.min(d.o,d.c))),mx2=x+CW/2;     cx.strokeStyle="rgba("+col+","+(al+.1)+")";cx.lineWidth=1.2;cx.beginPath();cx.moveTo(mx2,Y(d.h));cx.lineTo(mx2,by);cx.moveTo(mx2,bb);cx.lineTo(mx2,Y(d.l));cx.stroke();     cx.fillStyle="rgba("+col+","+al+")";cx.fillRect(x+2,by,CW-4,bb-by);if(liveC){cx.strokeStyle="rgba("+col+",1)";cx.strokeRect(x+2.5,by+.5,CW-5,bb-by-1)}}   cx.beginPath();e=null;for(var j=0;j<C.length;j++){var d=C[j];e=e===null?d.c:e+(d.c-e)*.15;var mx=j*CW-off+CW/2;if(j)cx.lineTo(mx,Y(e));else cx.moveTo(mx,Y(e))}   cx.strokeStyle="rgba(255,138,61,.7)";cx.lineWidth=1.6;cx.shadowColor="rgba(255,91,31,.8)";cx.shadowBlur=10;cx.stroke();cx.shadowBlur=0;   var lc=C[C.length-1],py=Y(lc.c),txt=lc.c.toFixed(2);   cx.setLineDash([4,5]);cx.strokeStyle="rgba(255,91,31,.55)";cx.beginPath();cx.moveTo(0,py);cx.lineTo(W,py);cx.stroke();cx.setLineDash([]);   cx.font="bold 11px Consolas, Menlo, monospace";var tw=cx.measureText(txt).width+12;   cx.fillStyle="rgba(255,91,31,.9)";cx.fillRect(W-tw-6,py-9,tw,18);cx.fillStyle="#fff";cx.textBaseline="middle";cx.fillText(txt,W-tw,py) } function step(){t++;   for(var i=0;i<cells.length*.01;i++){var c=cells[(Math.random()*cells.length)|0];if(c){c.v=num();c.f=1}}   for(var m=0;m<lines.length;m++){var L=lines[m];L.off+=L.sp;if(L.off>=L.step){L.off-=L.step;L.pts.shift();var v=L.pts[L.pts.length-1];L.pts.push((v+rnd(-1,1)*6)*.97)}}   var k=C[C.length-1];tick();k.c=price;k.h=Math.max(k.h,price);k.l=Math.min(k.l,price);   off+=CW/N;if(off>=CW){off-=CW;C.shift();C.push(newCandle())} } function loop(ts){if(!document.hidden&&ts-last>=40){last=ts;step();draw()}requestAnimationFrame(loop)} var rt;addEventListener("resize",function(){clearTimeout(rt);rt=setTimeout(function(){size();draw()},150)}); size();draw();requestAnimationFrame(loop); })();</script><div class="wrap" style="max-width:360px;margin-top:12vh">
<div class="card" style="padding:26px"><h1><span class="logo"><svg viewBox="0 0 512 512" width="38" height="38" aria-hidden="true"><defs><radialGradient id="mhBg" cx="35%" cy="25%" r="90%"><stop offset="0" stop-color="#1f1f22"/><stop offset=".6" stop-color="#121214"/><stop offset="1" stop-color="#070707"/></radialGradient><linearGradient id="mhFire" x1="226" y1="286" x2="376" y2="136" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#ff4f1f"/><stop offset="1" stop-color="#ffb04d"/></linearGradient><linearGradient id="mhIce" x1="190" y1="322" x2="290" y2="222" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#d4d4d8"/><stop offset="1" stop-color="#ffffff"/></linearGradient><filter id="mhGlow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="16"/></filter></defs><rect width="512" height="512" rx="116" fill="url(#mhBg)"/><g transform="translate(-7 7)" fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="M226 136H376V286" stroke="#ff5b1f" stroke-width="50" opacity=".6" filter="url(#mhGlow)"/><path d="M150 298H214V362" stroke="#ffffff" stroke-opacity=".35" stroke-width="32"/><path d="M190 222H290V322" stroke="url(#mhIce)" stroke-width="40"/><path d="M226 136H376V286" stroke="url(#mhFire)" stroke-width="50"/></g></svg></span><span class="grad">Momemtum Hunt</span></h1><p class="mut">Client dashboard - sign in</p>
<form method="post" action="/dashboard/login"><input type="text" name="username" placeholder="Username" autofocus autocomplete="username" autocapitalize="off" autocorrect="off" spellcheck="false" style="margin-bottom:10px">
<input type="password" name="password" id="pw" placeholder="Password" autocomplete="current-password" autocapitalize="off" autocorrect="off" spellcheck="false">
<label class="mut" style="display:block;margin-top:8px;font-size:13px"><input type="checkbox" style="width:auto" onclick="document.getElementById('pw').type=this.checked?'text':'password'"> Show password</label>
<p class="dn">{{ERR}}</p><button class="btn on" style="width:100%;padding:11px">Log in</button></form></div><p style="text-align:center;margin-top:14px"><a href="https://momemtumhunt.com/" style="color:#97a3c7;text-decoration:none;font-size:14px">&larr; Home</a></p></div></body></html>"""

PAGE_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="dark"><meta name="theme-color" content="#050505"><link rel="manifest" href="/dashboard/manifest.webmanifest"><link rel="apple-touch-icon" href="/dashboard/apple-touch-icon.png"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><meta name="apple-mobile-web-app-title" content="Momemtum Hunt">
<title>Momemtum Hunt - Dashboard</title><style>""" + _STYLE + """</style></head><body><canvas id="bgfx" aria-hidden="true"></canvas><script>(function(){ var cv=document.getElementById("bgfx");if(!cv||!cv.getContext)return; var cx=cv.getContext("2d"),W=0,H=0,R=1,cells=[],lines=[],C=[],CW=16,N=22,off=0,t=0,last=0,price=25750,ema=null; var still=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches; function rnd(a,b){return a+Math.random()*(b-a)} function num(){return (Math.random()*100).toFixed(2)} function tick(){price+=rnd(-1,1)*9+(25750-price)*.002;return price} function newCandle(){var o=C.length?C[C.length-1].c:price;return {o:o,c:o,h:o,l:o}} function size(){R=Math.min(window.devicePixelRatio||1,1.5);W=innerWidth;H=innerHeight;   cv.width=Math.round(W*R);cv.height=Math.round(H*R);cv.style.width=W+"px";cv.style.height=H+"px";cx.setTransform(R,0,0,R,0,0);   var cw=W<600?54:62;cells=[];for(var y=14;y<H;y+=18)for(var x=4;x<W;x+=cw)cells.push({x:x,y:y,v:num(),a:rnd(.10,.18),f:0});   CW=W<600?12:16;var need=Math.ceil(W/CW)+3;   while(C.length<need){var k=newCandle();for(var i=0;i<N;i++){tick();k.c=price;k.h=Math.max(k.h,price);k.l=Math.min(k.l,price)}C.push(k)}   while(C.length>need)C.shift();   lines=[];for(var m=0;m<2;m++){var pts=[],v=0;for(var q=0;q<=W/6+2;q++){v+=rnd(-1,1)*6;v*=.97;pts.push(v)}lines.push({base:H*(.16+.1*m),pts:pts,step:6,off:0,sp:rnd(1,1.6),a:.20+.06*m})} } function draw(){cx.clearRect(0,0,W,H);   cx.font="11px Consolas, Menlo, monospace";cx.textBaseline="top";   for(var i=0;i<cells.length;i++){var c=cells[i];if(c.f>0)c.f-=.04;     cx.fillStyle=c.f>0?"rgba(255,138,61,"+(c.a+c.f*.45).toFixed(3)+")":"rgba(255,255,255,"+c.a+")";cx.fillText(c.v,c.x,c.y)}   for(var m=0;m<lines.length;m++){var L=lines[m];cx.beginPath();     for(var k=0;k<L.pts.length;k++){var LX=k*L.step-L.off,LY=L.base+L.pts[k]*H*.0015;if(k)cx.lineTo(LX,LY);else cx.moveTo(LX,LY)}     cx.strokeStyle="rgba(255,91,31,"+L.a+")";cx.lineWidth=1.4;cx.stroke()}   var lo=1e9,hi=-1e9;for(var j=0;j<C.length;j++){lo=Math.min(lo,C[j].l);hi=Math.max(hi,C[j].h)}   var pad=(hi-lo)*.08+1,top=H*.34,bot=H*.92;lo-=pad;hi+=pad;   function Y(v){return bot-(v-lo)/(hi-lo)*(bot-top)}   cx.strokeStyle="rgba(255,255,255,.05)";cx.lineWidth=1;   for(var g=0;g<=4;g++){var gy=top+(bot-top)*g/4;cx.beginPath();cx.moveTo(0,gy);cx.lineTo(W,gy);cx.stroke()}   var e=null;   for(var j=0;j<C.length;j++){var d=C[j],x=j*CW-off,up=d.c>=d.o,liveC=j===C.length-1,al=liveC?.95:.62;     var col=up?"12,128,72":"170,22,44";var by=Y(Math.max(d.o,d.c)),bb=Math.max(by+1.5,Y(Math.min(d.o,d.c))),mx2=x+CW/2;     cx.strokeStyle="rgba("+col+","+(al+.1)+")";cx.lineWidth=1.2;cx.beginPath();cx.moveTo(mx2,Y(d.h));cx.lineTo(mx2,by);cx.moveTo(mx2,bb);cx.lineTo(mx2,Y(d.l));cx.stroke();     cx.fillStyle="rgba("+col+","+al+")";cx.fillRect(x+2,by,CW-4,bb-by);if(liveC){cx.strokeStyle="rgba("+col+",1)";cx.strokeRect(x+2.5,by+.5,CW-5,bb-by-1)}}   cx.beginPath();e=null;for(var j=0;j<C.length;j++){var d=C[j];e=e===null?d.c:e+(d.c-e)*.15;var mx=j*CW-off+CW/2;if(j)cx.lineTo(mx,Y(e));else cx.moveTo(mx,Y(e))}   cx.strokeStyle="rgba(255,138,61,.7)";cx.lineWidth=1.6;cx.shadowColor="rgba(255,91,31,.8)";cx.shadowBlur=10;cx.stroke();cx.shadowBlur=0;   var lc=C[C.length-1],py=Y(lc.c),txt=lc.c.toFixed(2);   cx.setLineDash([4,5]);cx.strokeStyle="rgba(255,91,31,.55)";cx.beginPath();cx.moveTo(0,py);cx.lineTo(W,py);cx.stroke();cx.setLineDash([]);   cx.font="bold 11px Consolas, Menlo, monospace";var tw=cx.measureText(txt).width+12;   cx.fillStyle="rgba(255,91,31,.9)";cx.fillRect(W-tw-6,py-9,tw,18);cx.fillStyle="#fff";cx.textBaseline="middle";cx.fillText(txt,W-tw,py) } function step(){t++;   for(var i=0;i<cells.length*.01;i++){var c=cells[(Math.random()*cells.length)|0];if(c){c.v=num();c.f=1}}   for(var m=0;m<lines.length;m++){var L=lines[m];L.off+=L.sp;if(L.off>=L.step){L.off-=L.step;L.pts.shift();var v=L.pts[L.pts.length-1];L.pts.push((v+rnd(-1,1)*6)*.97)}}   var k=C[C.length-1];tick();k.c=price;k.h=Math.max(k.h,price);k.l=Math.min(k.l,price);   off+=CW/N;if(off>=CW){off-=CW;C.shift();C.push(newCandle())} } function loop(ts){if(!document.hidden&&ts-last>=40){last=ts;step();draw()}requestAnimationFrame(loop)} var rt;addEventListener("resize",function(){clearTimeout(rt);rt=setTimeout(function(){size();draw()},150)}); size();draw();requestAnimationFrame(loop); })();</script><div class="wrap layout">
<div class="top hdr"><div><h1><span class="logo"><svg viewBox="0 0 512 512" width="38" height="38" aria-hidden="true"><defs><radialGradient id="mhBg" cx="35%" cy="25%" r="90%"><stop offset="0" stop-color="#1f1f22"/><stop offset=".6" stop-color="#121214"/><stop offset="1" stop-color="#070707"/></radialGradient><linearGradient id="mhFire" x1="226" y1="286" x2="376" y2="136" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#ff4f1f"/><stop offset="1" stop-color="#ffb04d"/></linearGradient><linearGradient id="mhIce" x1="190" y1="322" x2="290" y2="222" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#d4d4d8"/><stop offset="1" stop-color="#ffffff"/></linearGradient><filter id="mhGlow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="16"/></filter></defs><rect width="512" height="512" rx="116" fill="url(#mhBg)"/><g transform="translate(-7 7)" fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="M226 136H376V286" stroke="#ff5b1f" stroke-width="50" opacity=".6" filter="url(#mhGlow)"/><path d="M150 298H214V362" stroke="#ffffff" stroke-opacity=".35" stroke-width="32"/><path d="M190 222H290V322" stroke="url(#mhIce)" stroke-width="40"/><path d="M226 136H376V286" stroke="url(#mhFire)" stroke-width="50"/></g></svg></span><span>Momemtum Hunt <span class="grad" id="role">Dashboard</span></span></h1><div class="mut" id="sub">loading...</div></div>
<div><button class="btn red" onclick="killAll()">EXIT ALL</button>
<button class="btn" id="pwbtn" style="display:none" onclick="pwOpen()">Change password</button>
<form method="post" action="/dashboard/logout" style="display:inline"><button class="btn">Log out</button></form></div></div>
<div class="tabs" id="tabs"><button class="tab on" id="t_live" onclick="tab('live')">Live today</button><button class="tab" id="t_own" onclick="tab('own')" style="display:none">Portfolio owners</button><button class="tab" id="t_cls" onclick="tab('cls')" style="display:none">Clients</button><button class="tab" id="t_dr" onclick="tab('dr')" style="display:none">Daily results</button>
<button class="tab" id="t_bt" onclick="tab('bt')">Tested results</button><button class="tab" id="t_enq" onclick="tab('enq')" style="display:none">Enquiries <span class="ecount" id="ecount"></span></button><button class="tab" id="t_brk" onclick="tab('brk')" style="display:none">Brokers</button></div>
<div class="main">
<div id="clbox" class="pwbg" style="display:none" onclick="if(event.target===this)clClose()"><form class="card pwcard" id="clform" onsubmit="clSave(event)" style="max-height:92vh;overflow:auto">
<h2 style="margin:0 0 4px">Add a client</h2><p class="mut" id="clsub" style="margin:0 0 12px;font-size:13px">The admin approves every new client before any trades start. Paper mode.</p>
<input id="cl_name" placeholder="Client full name" maxlength="60" required autocomplete="off">
<input id="cl_mobile" placeholder="Mobile number" inputmode="tel" maxlength="16" required style="margin-top:8px" autocomplete="off">
<input id="cl_email" placeholder="Email (optional)" type="email" maxlength="120" style="margin-top:8px" autocomplete="off">
<select id="cl_broker" required style="width:100%;margin-top:8px;padding:11px 12px;font-size:15px"><option value="">Broker...</option></select>
<select id="cl_owner" style="display:none;width:100%;margin-top:8px;padding:11px 12px;font-size:15px"></select>
<input id="cl_capital" placeholder="Trading capital (Rs)" inputmode="numeric" required style="margin-top:8px" oninput="clLots()">
<div class="mut" id="cl_lots" style="font-size:12px;margin-top:4px"></div>
<label class="mut" style="display:block;margin-top:10px;font-size:14px"><input type="checkbox" id="cl_login" style="width:auto" onchange="$('cl_user').style.display=this.checked?'':'none'"> Create a dashboard login for this client</label>
<input id="cl_user" placeholder="Login username (e.g. ramesh)" maxlength="20" autocapitalize="off" spellcheck="false" style="display:none;margin-top:8px" autocomplete="off">
<p id="clmsg" style="min-height:18px;margin:8px 0;font-size:14px;white-space:pre-wrap"></p>
<div style="display:flex;gap:8px"><button class="btn on" id="clgo" style="flex:1;padding:11px">Send for approval</button><button type="button" class="btn" onclick="clClose()">Close</button></div></form></div>
<div id="owbox" class="pwbg" style="display:none" onclick="if(event.target===this)owClose()"><form class="card pwcard" id="owform" onsubmit="owSave(event)">
<h2 style="margin:0 0 4px">Add a portfolio owner</h2><p class="mut" style="margin:0 0 12px;font-size:13px">They can add their own clients (you approve them) and see only those clients. The login is sent to your Logins bot.</p>
<input id="ow_name" placeholder="Full name" maxlength="60" required autocomplete="off">
<input id="ow_user" placeholder="Login username (e.g. arjun)" maxlength="20" required autocapitalize="off" spellcheck="false" style="margin-top:8px" autocomplete="off">
<p id="owmsg" style="min-height:18px;margin:8px 0;font-size:14px;white-space:pre-wrap"></p>
<div style="display:flex;gap:8px"><button class="btn on" id="owgo" style="flex:1;padding:11px">Create login</button><button type="button" class="btn" onclick="owClose()">Close</button></div></form></div>
<div id="pwbox" class="pwbg" style="display:none" onclick="if(event.target===this)pwClose()"><form class="card pwcard" onsubmit="pwSave(event)">
<h2 style="margin:0 0 4px">Change password</h2><p class="mut" style="margin:0 0 12px;font-size:13px">At least 8 characters, with letters and a number.</p>
<input type="password" id="pw0" placeholder="Current password" autocomplete="current-password" autocapitalize="off" spellcheck="false" required>
<input type="password" id="pw1" placeholder="New password" autocomplete="new-password" autocapitalize="off" spellcheck="false" required style="margin-top:8px">
<input type="password" id="pw2" placeholder="New password again" autocomplete="new-password" autocapitalize="off" spellcheck="false" required style="margin-top:8px">
<label class="mut" style="display:block;margin-top:8px;font-size:13px"><input type="checkbox" style="width:auto" onclick="['pw0','pw1','pw2'].forEach(i=>$(i).type=this.checked?'text':'password')"> Show passwords</label>
<p id="pwmsg" style="min-height:18px;margin:8px 0;font-size:14px"></p>
<div style="display:flex;gap:8px"><button class="btn on" id="pwgo" style="flex:1;padding:11px">Save new password</button><button type="button" class="btn" onclick="pwClose()">Cancel</button></div></form></div>
<div id="me" style="display:none"></div>
<div id="enq" style="display:none">
<div class="top" style="margin-top:14px"><h2>Website enquiries <span class="mut" style="font-size:13px;font-weight:400">from the contact form on momemtumhunt.com</span></h2>
<div id="efil"></div></div>
<div class="clients" id="elist"></div></div>
<div id="brk" style="display:none">
<div class="top" style="margin-top:14px"><h2>Broker connections <span class="mut" style="font-size:13px;font-weight:400">one OpenAlgo gateway per account - real orders only for accounts you switch to LIVE</span></h2>
<button class="btn small" onclick="loadBrk()">&#8635; Refresh</button></div>
<div class="card" id="brkhead" style="margin-top:12px"></div>
<details class="card" style="margin-top:12px"><summary style="cursor:pointer;font-weight:700">How to connect an account (Zerodha or Fyers)</summary>
<ol style="margin:10px 0 0;padding-left:20px;line-height:1.7">
<li><b>Where the orders go out from</b> (the static IP the broker sees):<br>
<b>You / immediate family</b>: <b>Create gateway</b> below (or link a spare one). Address, username and password arrive on your Logins bot. Static IP: <code>191.215.51.70</code>.<br>
<b>Any other client</b>: rent a small VPS (Ubuntu, 1-2 GB, in the client's name). Log in to it as root and run:<br>
<code style="user-select:all;word-break:break-all">curl -fsSL https://momemtumhunt.com/gw/install.sh | bash -s -- --user CLIENTNAME</code><br>
After 5-10 minutes it shows the address, username, password, static IP and redirect URLs. Paste the address in <b>Own server</b> below and press <b>Link server</b>. Static IP: that VPS's IP.</li>
<li>Make the broker app, logged in as <b>that account's</b> broker login:<br>
<b>Zerodha</b>: <b>developers.kite.trade</b> &rarr; Create app &rarr; type <b>Personal</b> (free). Redirect URL: gateway address + <code>/zerodha/callback</code>. Zerodha client ID: the account's ID. Then Profile &rarr; <b>Static IPs</b>: add the static IP from step 1 on its own line (keep any IP already there; changes allowed once a week).<br>
<b>Fyers</b>: <b>myapi.fyers.in</b> &rarr; Dashboard &rarr; Create app. Redirect URL: gateway address + <code>/fyers/callback</code>. Tick the order permissions. If it asks for a static IP, enter the one from step 1.</li>
<li>Open the gateway (in normal Chrome, so copy/paste works), log in, change the password. <b>Broker configuration</b> &rarr; pick the broker &rarr; paste the key and secret &rarr; Save.<br>
Zerodha: API key + API secret. Fyers: <b>App ID</b> (ends with <code>-100</code>) as API key + <b>Secret ID</b> as API secret. The redirect URL there fills in by itself - it must match step 2 exactly.</li>
<li>Click <b>Login with Zerodha / Fyers</b> and log in with that account's ID, password and TOTP. <b>Repeat this every trading morning before 9:15</b> - broker sessions end daily.</li>
<li>In the gateway open <b>API Key</b> (top menu), copy it, paste it below and press <b>Save key</b>, then <b>Test connection</b> - it shows the account's cash.</li>
<li>When the account has funds: <b>Test connection</b> that morning, then <b>Go LIVE</b> and type LIVE. <b>Back to paper</b> stops it any time.</li></ol>
<p class="mut" style="margin:8px 0 0;font-size:12px">Static IP rule (SEBI/broker): <code>191.215.51.70</code> may be used only by you and your immediate family. Every other client must use their own server (step 1) before going LIVE.</p></details>
<div class="clients" id="brklist" style="margin-top:12px"></div></div>
<div id="dr" style="display:none">
<div class="top" style="margin-top:14px"><div><h2>Daily results <span class="mut" style="font-size:13px;font-weight:400">every closed trade, day by day, after charges - updates by itself as trades close</span></h2>
<div class="mut" style="font-size:12px" id="drnote"></div></div>
<div><select id="dracc" onchange="drPick(this.value)" style="width:auto"></select> <button class="btn small" onclick="loadDR()">&#8635; Refresh</button></div></div>
<div id="drbody"></div></div>
<div id="bt" style="display:none">
<div class="top"><div><h2>Tested results <span class="mut" style="font-size:13px;font-weight:400">real historical option prices, after charges</span></h2>
<div class="mut" style="font-size:12px" id="btnote"></div></div></div>
<div class="filters">
<div><span class="k">Strategies</span> <span id="fg"></span></div>
<div><span class="k">Period</span> <span id="fp"></span></div>
<div><span class="k">Lots per trade</span> <span id="fl"></span></div></div>
<div class="grid" id="btsum"></div>
<div class="card"><div class="k">Growth of P&amp;L (cumulative)</div><div id="btchart"></div><div id="btleg" class="legend"></div></div>
<div class="card" style="margin-top:12px"><div class="k">By strategy</div><div class="scroll" id="bttab"></div></div>
<div class="card" style="margin-top:12px"><div class="k">Year by year</div><div class="scroll" id="btyear"></div></div>
<div class="card" style="margin-top:12px"><div class="k">Month by month (latest first)</div><div class="scroll" id="btmon"></div></div>
<div class="card" style="margin-top:12px"><div class="top"><div class="k">Latest trades</div><select id="fs" onchange="renderBT()"></select></div>
<div class="scroll" id="bttr"></div></div>
</div>
<div id="live">
<div id="warn"></div>
<div id="reqs"></div>
<div class="top" style="margin-top:14px"><h2><span id="stitle">Strategy positions today</span> <span class="mut" style="font-size:13px;font-weight:400">(1 lot each, after charges)</span></h2>
<div class="mut" id="sstrats" style="font-size:12px"></div></div>
<div class="grid" id="ssum"></div><div class="card" id="strat"></div>
<div id="emps"></div>
<div class="top" style="margin-top:18px"><h2 style="margin:0"><span id="ctitle">Client accounts</span> <span class="mut" style="font-size:13px;font-weight:400" id="ltab"></span></h2>
<div><button class="btn" id="addow" style="display:none" onclick="owOpen()">+ Add portfolio owner</button> <button class="btn on" id="addcl" style="display:none" onclick="clOpen()">+ Add client</button></div></div>
<div class="grid" id="sum"></div><div class="clients" id="clients"></div></div>
<div id="own" style="display:none">
<div class="top" style="margin-top:14px"><h2 style="margin:0">Portfolio owners <span class="mut" style="font-size:13px;font-weight:400" id="ownsub"></span></h2>
<div><button class="btn small" onclick="ownAll(true)">Open all</button> <button class="btn small" onclick="ownAll(false)">Close all</button> <button class="btn on small" onclick="owOpen()">+ Add portfolio owner</button></div></div>
<div id="ownlist" style="margin-top:12px"></div></div>
<div id="cls" style="display:none">
<div class="top" style="margin-top:14px"><h2 style="margin:0">All clients</h2>
<div style="display:flex;gap:8px;flex-wrap:wrap"><select id="cfil" onchange="CF=this.value;localStorage.setItem('clsFil',CF);if(LASTD)renderCls(LASTD)"></select>
<input id="csrch" placeholder="Search name" style="width:170px;padding:6px 10px;font-size:14px" oninput="if(LASTD)renderCls(LASTD)" autocomplete="off"> <button class="btn on small" onclick="clOpen()">+ Add client</button></div></div>
<div class="clients" id="clist" style="margin-top:12px"></div></div></div>
<aside id="side">
<div class="card"><div class="row" style="margin:0"><div class="k">Market</div><span class="mut" style="font-size:11px" id="mkas"></span></div><div id="mkidx"><div class="mut" style="font-size:13px">Loading...</div></div></div>
<div class="card"><div class="row" style="margin:0"><div class="k">Top movers <span style="text-transform:none;letter-spacing:0;font-weight:400" id="mvsub">(NIFTY 200)</span></div><span class="mut" style="font-size:11px" id="mkbr"></span></div>
<div class="stabs"><button class="btn small on" id="mvg" onclick="mvTab('g')">&#9650; Top gainers</button><button class="btn small" id="mvl" onclick="mvTab('l')">&#9660; Top losers</button></div><div id="mkmov"></div></div>
<div class="card"><div class="row" style="margin:0"><div class="k">Market events</div><span class="mut" style="font-size:11px">next 6 weeks</span></div><div id="mkev"><div class="mut" style="font-size:13px">Loading...</div></div></div>
<div class="card"><div class="row" style="margin:0"><div class="k">Market news</div><span class="mut" style="font-size:11px">ET &middot; Mint &middot; Business Standard</span></div><div class="news" id="mknews"><div class="mut" style="font-size:13px">Loading...</div></div></div>
</aside></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const rs=x=>x==null?'-':(x<0?'-':'')+'Rs '+Math.abs(x).toLocaleString('en-IN',{maximumFractionDigits:0});
const px=x=>x==null?'-':Number(x).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const cls=x=>x>0?'up':x<0?'dn':'';
async function post(body){const r=await fetch('/dashboard/action',{method:'POST',credentials:'same-origin',
  headers:{'Content-Type':'application/json','X-Dash':'1'},body:JSON.stringify(body)});
  if(r.status==401){location.reload();return}const j=await r.json();alert(j.message||j.error);load()}
let BROKERS=[], LOTT=[];
const SST={pending:'Waiting for approval',approved:'Approved',rejected:'Rejected'};
async function loadReqs(){if(ROLE!=='admin'&&ROLE!=='owner')return;
  let r;try{r=await fetch('/dashboard/clientreq',{credentials:'same-origin'})}catch(_){return}if(!r.ok)return;const d=await r.json();BROKERS=d.brokers||[];
  const it=d.items||[], pend=it.filter(x=>x.status==='pending'), done=it.filter(x=>x.status!=='pending').slice(0,5);
  if(ROLE==='admin'&&!pend.length){$('reqs').innerHTML='';return}
  if(ROLE==='owner'&&!it.length){$('reqs').innerHTML='';return}
  const row=x=>`<div class="card" style="margin-top:8px"><div class="top"><div><b>${esc(x.name)}</b> <span class="mut" style="font-size:13px">${esc(x.broker)} · capital ${rs(x.capital)}</span>
    <div class="mut" style="font-size:12px;margin-top:2px">${ROLE==='admin'?'by '+esc(x.owner_name)+' · ':''}mobile ${esc(x.mobile)}${x.email?' · '+esc(x.email):''}${x.username?' · login '+esc(x.username):''} · ${esc(x.time)}</div></div>
    <div>${ROLE==='admin'&&x.status==='pending'?`<button class="btn on small" onclick="reqAct('${x.id}','approve','${esc(x.name).replace(/'/g,'')}')">Approve</button> <button class="btn small" onclick="reqAct('${x.id}','reject','${esc(x.name).replace(/'/g,'')}')">Reject</button>`
      :`<span class="${x.status==='approved'?'up':x.status==='rejected'?'dn':'mut'}" style="font-size:13px;font-weight:700">${SST[x.status]}</span>`}</div></div></div>`;
  $('reqs').innerHTML=ROLE==='admin'?`<h2 style="margin-top:18px">Clients waiting for approval <span class="dn">(${pend.length})</span></h2>`+pend.map(row).join('')
    :`<h2 style="margin-top:18px">Your client requests</h2>`+pend.concat(done).map(row).join('')}
async function reqAct(id,action,name){if(!confirm((action==='approve'?'Approve ':'Reject ')+name+'?'+(action==='approve'?' Paper trading starts with the next signal.':'')))return;
  const r=await fetch('/dashboard/clientreq',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},body:JSON.stringify({action,id})});
  const j=await r.json().catch(()=>({}));if(!r.ok||!j.ok)alert(j.error||'Failed');else if(j.problem)alert('Added, but clients.json reports: '+j.problem);loadReqs();load()}
function clLots(){const c=+($('cl_capital').value||'').replace(/[^0-9]/g,'');let n=0;for(const[k,v]of LOTT)if(c>=k)n=v;
  $('cl_lots').textContent=c?(n?n+' lots per trade at this capital':'Below the lowest step - no trades'):''}
function clOpen(){$('clgo').style.display='';$('clform').reset();$('cl_user').style.display='none';$('clmsg').textContent='';$('clgo').disabled=false;
  const A=ROLE==='admin';$('clsub').textContent=A?'Starts right away in paper mode, no approval needed. Go LIVE later from the Brokers tab.':'The admin approves every new client before any trades start. Paper mode.';
  $('clgo').textContent=A?'Add client':'Send for approval';$('cl_owner').style.display=A?'':'none';
  if(A)$('cl_owner').innerHTML='<option value="">Portfolio owner: Direct (your own client)</option>'+Object.entries(EMPS).sort((a,b)=>String(a[1]).localeCompare(String(b[1]))).map(([k,v])=>`<option value="${esc(k)}">Portfolio owner: ${esc(v)}</option>`).join('');
  $('cl_broker').innerHTML='<option value="">Broker...</option>'+BROKERS.map(b=>`<option>${esc(b)}</option>`).join('');$('clbox').style.display='flex';$('cl_name').focus()}
function clClose(){$('clbox').style.display='none'}
async function clSave(e){e.preventDefault();const m=$('clmsg');m.className='mut';m.textContent='Sending...';$('clgo').disabled=true;
  const num=id=>($(id).value||'').replace(/[^0-9.]/g,'');
  const A=ROLE==='admin';
  const body={action:A?'add_client':'add',owner:$('cl_owner').value,name:$('cl_name').value,mobile:$('cl_mobile').value,email:$('cl_email').value,broker:$('cl_broker').value,
    capital:num('cl_capital'),login:$('cl_login').checked,username:$('cl_user').value};
  try{const r=await fetch(A?'/dashboard/people':'/dashboard/clientreq',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},body:JSON.stringify(body)});
    const j=await r.json().catch(()=>({}));
    if(r.ok&&j.ok&&A){m.className='up';m.textContent='Client added - paper trading starts with the next signal.'+(j.problem?`\n\nNote: ${j.problem}`:'')+(j.password?`\n\nClient login:\nUsername: ${j.username}\nPassword: ${j.password}\n\nAlso sent to your Logins bot.`:'');
      $('clgo').style.display='none';if(!j.password&&!j.problem)setTimeout(clClose,1800);load()}
    else if(r.ok&&j.ok){m.className='up';m.textContent='Sent to the admin for approval.'+(j.password?`\n\nClient login (works after approval):\nUsername: ${j.username}\nPassword: ${j.password}\n\nCopy it now - it is shown only once.`:'');
      $('clgo').style.display=j.password?'none':'';if(!j.password)setTimeout(clClose,1800);loadReqs()}
    else{m.className='dn';m.textContent=j.error||'Could not send.';$('clgo').disabled=false}}
  catch(_){m.className='dn';m.textContent='No connection - try again.';$('clgo').disabled=false}}
function owOpen(){$('owform').reset();$('owmsg').textContent='';$('owgo').disabled=false;$('owgo').style.display='';$('owbox').style.display='flex';$('ow_name').focus()}
function owClose(){$('owbox').style.display='none'}
async function owSave(e){e.preventDefault();const m=$('owmsg');m.className='mut';m.textContent='Creating...';$('owgo').disabled=true;
  try{const r=await fetch('/dashboard/people',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},
      body:JSON.stringify({action:'add_owner',name:$('ow_name').value,username:$('ow_user').value})});const j=await r.json().catch(()=>({}));
    if(r.ok&&j.ok){m.className='up';m.textContent=`Portfolio owner created.\n\nUsername: ${j.username}\nPassword: ${j.password}\n\nAlso sent to your Logins bot - forward it to them.`;$('owgo').style.display='none';load()}
    else{m.className='dn';m.textContent=j.error||'Could not create.';$('owgo').disabled=false}}
  catch(_){m.className='dn';m.textContent='No connection - try again.';$('owgo').disabled=false}}
function pwOpen(){['pw0','pw1','pw2'].forEach(i=>$(i).value='');$('pwmsg').textContent='';$('pwmsg').className='';$('pwbox').style.display='flex';$('pw0').focus()}
function pwClose(){$('pwbox').style.display='none'}
async function pwSave(e){e.preventDefault();const m=$('pwmsg'),n=$('pw1').value;m.className='dn';
  if(n!==$('pw2').value){m.textContent='The two new passwords are not the same.';return}
  $('pwgo').disabled=true;m.className='mut';m.textContent='Saving...';
  try{const r=await fetch('/dashboard/password',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},
    body:JSON.stringify({old:$('pw0').value,new:n})});const j=await r.json().catch(()=>({}));
    if(r.ok&&j.ok){m.className='up';m.textContent='Password changed. Use the new one next time you log in.';setTimeout(pwClose,2200)}
    else{m.className='dn';m.textContent=j.error||'Could not change the password.'}}
  catch(_){m.className='dn';m.textContent='No connection - try again.'}
  $('pwgo').disabled=false}
function killAll(){if(confirm('Exit EVERY open trade in EVERY client account now?'))post({action:'killall'})}
function toggle(name,stop){if(confirm((stop?'Stop new entries for ':'Allow new entries for ')+name+'?'))post({action:stop?'stop':'start',client:name})}
const AV=['linear-gradient(135deg,#ff5b1f,#7a1d00)','linear-gradient(135deg,#ff8a3d,#a3300a)','linear-gradient(135deg,#ffb04d,#b8450f)','linear-gradient(135deg,#ff4d2e,#5c1300)','linear-gradient(135deg,#ff7a1a,#3d1a0a)','linear-gradient(135deg,#f97316,#7c2d12)'];
const BRK={zerodha:'#60a5fa',fyers:'#22e39a','angel one':'#ffb547',dhan:'#a78bfa',upstox:'#f472b6'};
function card(c){
  const tot=c.realized+c.mtm, lim=c.max_loss?Math.min(100,Math.max(0,-tot)/c.max_loss*100):0;
  const fixed=Object.values(c.strategies).some(n=>n!==c.lots);
  const strat=(c.capital?`<b style="color:#eef2ff">Capital ${rs(c.capital)} &rarr; ${c.lots} lot${c.lots==1?'':'s'} per trade</b><br>`:'')+
    (Object.entries(c.strategies).map(([s,n])=>esc(s)+(fixed||!c.capital?' x'+n:'')).join(', ')||'no strategies');
  const open=c.open.length?'<table><tr><th>Open</th><th>In</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Now</th><th class=n>P&amp;L</th></tr>'+
    c.open.map(o=>`<tr><td>${esc(o.contract)}<div class=mut>${esc(o.strategy)}</div></td><td>${esc(o.t)}</td><td class=n>${o.qty}</td>
    <td class=n>${px(o.buy)}</td><td class=n>${px(o.ltp)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'<div class="mut" style="margin-top:6px">No open trades</div>';
  const closed=c.closed.length?'<table><tr><th>Closed '+SES+'</th><th>Time</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Sell</th><th class=n>P&amp;L</th></tr>'+
    c.closed.map(o=>`<tr><td>${esc(o.contract)}<div class=mut>${esc(o.strategy)} - ${esc(o.reason)}</div></td><td>${esc(o.t_in)}-${esc(o.t_out)}</td>
    <td class=n>${o.qty}</td><td class=n>${px(o.buy)}</td><td class=n>${px(o.sell)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'';
  const stopped=c.status==='stopped';
  const sc=c.status==='active'?'s-active':stopped?'s-stopped':'s-loss', av=AV[[...c.name].reduce((a,ch)=>a+ch.charCodeAt(0),0)%AV.length];
  const bc=BRK[(c.broker||'').toLowerCase()]||'#ff8a3d';
  return `<div class="card ccard ${sc}"><div class=row><div><span class=avatar style="background:${av}">${esc(c.name.split(' ').map(w=>w[0]).join('').slice(0,2).toUpperCase())}</span><b style="font-size:15px">${esc(c.name)}</b><span class=badge style="color:${bc};border-color:${bc}55;background:${bc}1f">${esc(c.broker||'?')}</span>
    <span class="badge ${esc(c.mode)}">${esc(c.mode).toUpperCase()}</span>${ROLE==='admin'?`<span class=badge style="color:#ffb08a;border-color:#ff8a3d55;background:#ff8a3d14">${c.employee?esc(EMPS[c.employee]||c.employee):'direct'}</span>`:''}</div>
    <span class="st ${c.status==='active'?'active':stopped?'stopped':'loss'}">${esc(c.status)}</span></div>
    <div class=mut style="font-size:12px;margin-top:4px">${strat}</div>
    <div class=row><div><div class=k>${SES==='today'?'Today':SES} (closed)</div><div class="v ${cls(c.realized)}">${rs(c.realized)}</div></div>
    <div><div class=k>Open P&amp;L</div><div class="v ${cls(c.mtm)}">${rs(c.mtm)}</div></div>
    <div><div class=k>Total</div><div class="v ${cls(tot)}">${rs(tot)}</div></div></div>
    ${c.max_loss?`<div class=k style="margin-top:6px">Loss limit ${rs(-c.max_loss)} - used ${lim.toFixed(0)}%</div><div class=bar><i style="width:${lim}%"></i></div>`:''}
    ${open}${closed}
    <div style="margin-top:8px">${c.status==='removed from clients.json'||c.status==='off in clients.json'?'':
      `<button class="btn small" onclick='toggle(${JSON.stringify(c.name)},${!stopped})'>${stopped?'Start':'Stop'} new entries</button>`}</div></div>`}
const GL={INDEX_INTRADAY:'Index options intraday',EXPIRY:'Expiry day'};
function renderStrat(d){
  $('stitle').textContent=d.groups.map(g=>GL[g]||g).join(' + ')+' - positions '+SES;
  $('sstrats').textContent='Strategies: '+d.known.join(', ');
  const rows=d.strat;
  const sum=a=>a.reduce((s,r)=>s+(r.pnl||0),0);
  const closed=rows.filter(r=>!r.open), opn=rows.filter(r=>r.open), wins=closed.filter(r=>(r.pnl||0)>0).length;
  $('ssum').innerHTML=[['Total P&amp;L',`<span class=${cls(sum(rows))}>${rs(sum(rows))}</span>`],
    ['Closed P&amp;L',`<span class=${cls(sum(closed))}>${rs(sum(closed))}</span>`],['Open P&amp;L',`<span class=${cls(sum(opn))}>${rs(sum(opn))}</span>`],
    ['Trades',`${rows.length} <span class=mut style="font-size:13px">(${opn.length} open)</span>`],
    ['Won / Lost',`<span class=up>${wins}</span> / <span class=dn>${closed.length-wins}</span>`]]
    .map(([k,v])=>`<div class=card><div class=k>${k}</div><div class=v>${v}</div></div>`).join('');
  if(!rows.length){$('strat').innerHTML='<div class=mut>No positions today yet.</div>';return}
  const groups=[...new Set(rows.map(r=>r.group_label))];
  let h='<div class=scroll><table><tr><th>Position</th><th>In</th><th class=n>Buy</th><th>Out</th><th class=n>Sell / Now</th><th class=n>P&amp;L</th></tr>';
  for(const g of groups){const gr=rows.filter(r=>r.group_label===g);
    h+=`<tr class=grp><td colspan=6>${esc(g)}</td></tr>`+gr.map(r=>`<tr><td>${esc(r.contract)} <span class=mut>(${r.lot})</span>
      <div class=mut>${esc(r.strategy)}${r.reason?' - '+esc(r.reason):''}</div></td>
      <td>${esc(r.t_in)}</td><td class=n>${px(r.buy)}</td><td>${r.open?'<b class=up>OPEN</b>':esc(r.t_out)}</td>
      <td class=n>${px(r.now)}</td><td class="n ${cls(r.pnl)}">${rs(r.pnl)}</td></tr>`).join('')+
      `<tr class=sub><td colspan=5>Subtotal</td><td class="n ${cls(sum(gr))}">${rs(sum(gr))}</td></tr>`}
  $('strat').innerHTML=h+`<tr class=sub><td colspan=5>TOTAL</td><td class="n ${cls(sum(rows))}">${rs(sum(rows))}</td></tr></table></div>`}
async function load(){
  let r;try{r=await fetch('/dashboard/api',{credentials:'same-origin'})}catch(e){$('sub').textContent='server not reachable - retrying';return}
  if(r.status==401){location.reload();return}const d=await r.json();setRole(d);
  if(d.role==='client'){renderMe(d);return}
  LOTT=d.lot_table||[];renderStrat(d);renderEmps(d);if(d.role==='admin'){renderOwners(d);renderCls(d)}if(!(REQN++%6))loadReqs();if(REQN%12===0&&$('dr').style.display==='')loadDR();
  $('ltab').textContent='(lots by capital: '+d.lot_table.map(([c,n])=>rs(c)+' = '+n).join(', ')+')';
  const real=d.clients.reduce((a,c)=>a+c.realized,0), mtm=d.clients.reduce((a,c)=>a+c.mtm,0), nopen=d.clients.reduce((a,c)=>a+c.open.length,0);
  $('sub').innerHTML=`<span class=dot style="background:${d.kite?'#22e39a':'#ff5577'}"></span>Kite ${d.kite?'logged in':'NOT logged in'}
    &nbsp;·&nbsp; alerts ${d.paused?'<b class=dn>PAUSED</b>':'on'} &nbsp;·&nbsp; last scan ${esc(d.last_scan||'-')} &nbsp;·&nbsp; ${esc(d.now)}`;
  $('warn').innerHTML=(d.mode==='off'?'<div class=warn>Client execution is OFF (EXEC_MODE=off) - nothing is copied to clients.</div>':'')+
    (nopen&&!d.prices_live?'<div class=warn>No live prices right now (Kite not logged in or market closed) - open P&amp;L not shown.</div>':'')+
    d.problems.map(p=>`<div class=warn>clients.json: ${esc(p)}</div>`).join('');
  $('sum').innerHTML=[['Execution',esc(d.mode.toUpperCase())],['Clients',d.clients.length],['Open trades',nopen],
    ['Closed '+SES,`<span class=${cls(real)}>${rs(real)}</span>`],['Open P&amp;L',`<span class=${cls(mtm)}>${rs(mtm)}</span>`],
    ['Total '+SES,`<span class=${cls(real+mtm)}>${rs(real+mtm)}</span>`]].map(([k,v])=>`<div class=card><div class=k>${k}</div><div class=v>${v}</div></div>`).join('');
  $('clients').innerHTML=d.clients.length?d.clients.map(card).join(''):`<div class="card mut">${d.role==='owner'?'No clients yet - tap + Add client to add one.':'No clients - fill clients.json.'}</div>`}
// ---------------------------------------------------------------- roles
let ROLE=null, EMPS={}, SES='today', REQN=0;
const RT={admin:'Admin Dashboard',owner:'Portfolio Owner',client:'My Account'};
function setRole(d){EMPS=d.employees||{};SES=d.session||'today';if(d.role==='admin'){const c=d.enq_new||0;$('ecount').textContent=c||'';$('ecount').style.display=c?'':'none'}$('pwbtn').style.display=d.can_pw?'':'none';if(ROLE===d.role)return;ROLE=d.role;
  $('role').textContent=RT[d.role]||'Dashboard';document.title='Momemtum Hunt - '+(RT[d.role]||'Dashboard');
  const kb=document.querySelector('.btn.red');if(kb&&d.role!=='admin')kb.style.display='none';
  if(d.role==='owner')$('addcl').style.display='';
  if(d.role==='admin'){$('addcl').style.display='';$('addow').style.display=''}
  if(d.role==='admin'){$('t_live').textContent='Admin panel';$('t_own').style.display='';$('t_cls').style.display='';
    $('ctitle').textContent='All accounts';$('clients').style.display='none';
    $('reqs').after($('addcl').parentElement.parentElement,$('sum'),$('emps'));   /* admin panel: totals and owners first, strategy table below */
    const sv=localStorage.getItem('dashTab');if(sv==='own'||sv==='cls')tab(sv)}
  if(d.role==='admin'){$('t_enq').style.display='';$('t_brk').style.display='';const sv=localStorage.getItem('dashTab');if(sv==='enq'||sv==='brk')tab(sv)}
  if(d.role==='client'){$('tabs').style.display='none';$('live').style.display='none';$('bt').style.display='none';$('me').style.display=''}
  if(d.role==='owner')$('ctitle').textContent='My clients';
  if(d.role==='admin'||d.role==='owner'){$('t_dr').style.display='';if(localStorage.getItem('dashTab')==='dr')tab('dr')}}
const rsx=x=>`<span class=${cls(x)}>${rs(x)}</span>`, KC=(k,v,sub)=>`<div class=card><div class=k>${k}</div><div class=v>${v}</div>${sub?`<div class=mut style="font-size:12px;margin-top:2px">${sub}</div>`:''}</div>`;
function renderEmps(d){
  if(d.role!=='admin'||!Object.keys(EMPS).length&&!d.clients.some(c=>c.employee)){$('emps').innerHTML='';return}
  const g={};for(const c of d.clients){const k=c.employee||'';(g[k]=g[k]||[]).push(c)}
  const keys=[...new Set([...Object.keys(EMPS),...Object.keys(g)])].sort((a,b)=>(a===''?1:0)-(b===''?1:0)||a.localeCompare(b));
  $('emps').innerHTML='<h2 style="margin-top:18px">Portfolio owners <span class="mut" style="font-size:13px;font-weight:400">(their clients, '+SES+')</span></h2><div class=grid>'+
    keys.map(k=>{const cs=g[k]||[],real=cs.reduce((a,c)=>a+c.realized,0),mtm=cs.reduce((a,c)=>a+c.mtm,0),cap=cs.reduce((a,c)=>a+(c.capital||0),0);
      return KC(k?esc(EMPS[k]||k):'Direct clients',rsx(real+mtm),`${cs.length} client${cs.length==1?'':'s'} &middot; capital ${rs(cap)}`)
        .replace('<div class=card>',`<div class=card style="cursor:pointer" title="Open" onclick="goOwner('${k}')">`)}).join('')+'</div>'}
// ---------------------------------------------------------------- admin: portfolio owners + all clients
let OPEN=new Set(JSON.parse(localStorage.getItem('ownOpen')||'[]')), CF=localStorage.getItem('clsFil')||'*', LASTD=null;
function ownSave(){localStorage.setItem('ownOpen',JSON.stringify([...OPEN]))}
function ownToggle(k,el){el.open?OPEN.add(k):OPEN.delete(k);ownSave()}
function ownAll(o){OPEN=new Set(o?ownKeys(LASTD||{clients:[]}).keys:[]);ownSave();if(LASTD)renderOwners(LASTD)}
function goOwner(k){OPEN.add(k);ownSave();tab('own');if(LASTD)renderOwners(LASTD);const el=$('own_'+(k||'direct'));if(el)el.scrollIntoView({behavior:'smooth',block:'start'})}
function ownKeys(d){const g={};for(const c of d.clients){const k=c.employee||'';(g[k]=g[k]||[]).push(c)}
  const keys=[...new Set([...Object.keys(EMPS),...Object.keys(g),''])].sort((a,b)=>(a===''?1:0)-(b===''?1:0)||String(EMPS[a]||a).localeCompare(String(EMPS[b]||b)));
  return {g,keys}}
function renderOwners(d){LASTD=d;const {g,keys}=ownKeys(d);
  $('ownsub').textContent='('+keys.filter(k=>k).length+' owners, '+d.clients.length+' accounts, '+SES+')';
  $('ownlist').innerHTML=keys.map(k=>{const cs=g[k]||[],real=cs.reduce((a,c)=>a+c.realized,0),mtm=cs.reduce((a,c)=>a+c.mtm,0),
      cap=cs.reduce((a,c)=>a+(c.capital||0),0),op=cs.reduce((a,c)=>a+c.open.length,0);
    return `<details class="card own" id="own_${k||'direct'}" ${OPEN.has(k)?'open':''} ontoggle="ownToggle('${k}',this)"><summary><div class=orow>
      <div><span class=chev>&#9656;</span><b style="font-size:16px">${k?esc(EMPS[k]||k):'Direct clients (your own)'}</b>
      <div class=mut style="font-size:12px;margin:3px 0 0 18px">${k?'login '+esc(k)+' &middot; ':''}${cs.length} account${cs.length==1?'':'s'} &middot; capital ${rs(cap)} &middot; ${op} open trade${op==1?'':'s'}</div></div>
      <div style="text-align:right"><div class=k>${SES==='today'?'Today':SES}</div><div class="v ${cls(real+mtm)}" style="font-size:18px">${rs(real+mtm)}</div></div></div></summary>
      <div class=clients style="margin-top:12px">${cs.length?cs.map(card).join(''):'<div class=mut>No accounts yet.</div>'}</div></details>`}).join('')}
function renderCls(d){LASTD=d;const {g,keys}=ownKeys(d),sel=$('cfil');
  const opts=[['*','All clients ('+d.clients.length+')'],...keys.map(k=>[k,(k?EMPS[k]||k:'Direct (your own)')+' ('+(g[k]||[]).length+')'])];
  const sig=JSON.stringify(opts);if(sel.dataset.sig!==sig){sel.innerHTML=opts.map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join('');sel.dataset.sig=sig}
  if(!opts.some(o=>o[0]===CF))CF='*';sel.value=CF;
  const q=$('csrch').value.trim().toLowerCase();
  const list=d.clients.filter(c=>(CF==='*'||(c.employee||'')===CF)&&(!q||c.name.toLowerCase().includes(q)));
  $('clist').innerHTML=list.length?list.map(card).join(''):'<div class="card mut">No clients match.</div>'}
const MN3=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const fday=s=>{const d=new Date(s+'T00:00');return d.getDate()+' '+MN3[d.getMonth()]+' '+d.getFullYear()};
function bars(days){if(!days.length)return '<div class=mut>No history yet - it fills up day by day.</div>';
  const W=1000,H=200,p=6,n=days.length,bw=Math.max(4,(W-2*p)/n-4),mx=Math.max(1,...days.map(x=>Math.abs(x.pnl))),Y0=H/2;
  return `<svg viewBox="0 0 ${W} ${H+18}" style="width:100%;height:auto;display:block"><line x1=0 x2=${W} y1=${Y0} y2=${Y0} stroke="#3f3f46"/>`+
    days.map((x,i)=>{const h=Math.abs(x.pnl)/mx*(H/2-8),X=p+i*((W-2*p)/n);
      return `<rect x="${X.toFixed(1)}" y="${(x.pnl>=0?Y0-h:Y0).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1,h).toFixed(1)}" rx="3" fill="${x.pnl>=0?'#22e39a':'#ff5577'}"><title>${fday(x.day)}: ${rs(x.pnl)}</title></rect>`}).join('')+
    `<text x="${p}" y="${H+14}">${fday(days[0].day)}</text><text x="${W-p}" y="${H+14}" text-anchor="end">${fday(days.at(-1).day)}</text></svg>`}
function renderMe(d){
  $('sub').innerHTML=`<span class=dot style="background:${d.prices_live?'#22e39a':'#97a3c7'}"></span>${d.prices_live?'Live prices':'Market closed / prices not live'} &nbsp;·&nbsp; ${esc(d.now)}`;
  const c=d.clients[0];if(!c){$('me').innerHTML='<div class="card mut" style="margin-top:14px">Your account is not set up yet - please contact us.</div>';return}
  const h=d.history||{days:[],months:[],total:0,trades:0,recent:[]}, today=c.realized+c.mtm, ym=new Date().toISOString().slice(0,7);
  const month=(h.months.find(m=>m.month===ym)||{pnl:0}).pnl+c.mtm, total=h.total+c.mtm;
  const st=c.status==='active'?'<span class="st active">Trading</span>':c.status==='loss limit hit'?'<span class="st loss">Paused today - loss limit</span>':'<span class="st stopped">Paused</span>';
  const open=c.open.length?'<table><tr><th>Position</th><th>Bought</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Now</th><th class=n>P&amp;L</th></tr>'+
    c.open.map(o=>`<tr><td>${esc(o.contract)}</td><td>${esc(o.t)}</td><td class=n>${o.qty}</td><td class=n>${px(o.buy)}</td><td class=n>${px(o.ltp)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut style="margin-top:6px">No open positions right now.</div>';
  const closed=c.closed.length?'<table><tr><th>Position</th><th>Time</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Sell</th><th class=n>P&amp;L</th></tr>'+
    c.closed.map(o=>`<tr><td>${esc(o.contract)}</td><td>${esc(o.t_in)}-${esc(o.t_out)}</td><td class=n>${o.qty}</td><td class=n>${px(o.buy)}</td><td class=n>${px(o.sell)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut style="margin-top:6px">No closed trades today.</div>';
  const mon=h.months.length?'<table><tr><th>Month</th><th class=n>Trades</th><th class=n>P&amp;L</th></tr>'+h.months.slice().reverse().map(m=>
    `<tr><td>${MN3[+m.month.slice(5)-1]} ${m.month.slice(0,4)}</td><td class=n>${m.n}</td><td class="n ${cls(m.pnl)}">${rs(m.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut>No history yet.</div>';
  const rec=h.recent.length?'<table><tr><th>Date</th><th>Position</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Sell</th><th class=n>P&amp;L</th></tr>'+h.recent.map(o=>
    `<tr><td>${esc(fday(o.day))}</td><td>${esc(o.contract)}</td><td class=n>${o.qty}</td><td class=n>${px(o.buy)}</td><td class=n>${px(o.sell)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut>No trades yet.</div>';
  $('me').innerHTML=`<div class="card ccard ${c.status==='active'?'s-active':'s-loss'}" style="margin-top:16px"><div class=row><div>
      <span class=avatar style="background:linear-gradient(135deg,#ff5b1f,#7a1d00)">${esc(c.name.split(' ').map(w=>w[0]).join('').slice(0,2).toUpperCase())}</span>
      <b style="font-size:17px">Welcome, ${esc(c.name)}</b><span class=badge>${esc(c.broker||'')}</span></div>${st}</div>
      <div class=mut style="margin-top:6px">Capital ${rs(c.capital)} &rarr; ${c.lots} lot${c.lots==1?'':'s'} per trade${h.since?' &middot; trading with us since '+esc(fday(h.since)):''}</div></div>
    <div class=grid>${KC(SES==='today'?'Today':SES,rsx(today),c.mtm?`open ${rs(c.mtm)}`:'')}${KC('This month',rsx(month))}${KC('Since start',rsx(total),`${h.trades} trades`)}
      ${KC('Return on capital',c.capital?`<span class=${cls(total)}>${(total/c.capital*100).toFixed(1)}%</span>`:'-','since start')}${KC('Open positions',c.open.length)}</div>
    <div class=card><div class=k>Open positions</div><div class=scroll>${open}</div></div>
    <div class=card style="margin-top:12px"><div class=k>Closed ${SES}</div><div class=scroll>${closed}</div></div>
    <div class=card style="margin-top:12px"><div class=k>Daily P&amp;L</div>${bars(h.days.slice(-60))}</div>
    <div class=grid style="grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr))">
      <div class=card><div class=k>Month by month</div><div class=scroll>${mon}</div></div>
      <div class=card><div class=k>Recent trades</div><div class=scroll style="max-height:420px;overflow-y:auto">${rec}</div></div></div>
    <div class=mut style="font-size:12px;margin-top:10px">Figures are after brokerage and charges. Past performance does not guarantee future results.</div>`}
// ---------------------------------------------------------------- daily results (admin + owners)
let DR=null, DRA=localStorage.getItem('drAcc')||'*', DROPEN=null;
function drPick(v){DRA=v;localStorage.setItem('drAcc',v);loadDR()}
function drDay(k,el){DROPEN=el.open?k:(DROPEN===k?null:DROPEN)}
async function loadDR(){const q=DRA!=='*'?'?client='+encodeURIComponent(DRA):'';let r;
  try{r=await fetch('/dashboard/history'+q,{credentials:'same-origin'})}catch(e){$('drnote').textContent='server not reachable';return}
  if(r.status==401){location.reload();return}DR=await r.json();renderDR()}
function renderDR(){const d=DR;if(!d||d.error){$('drbody').innerHTML='<div class="card dn">'+esc((d||{}).error||'Not loaded')+'</div>';return}
  const E=d.employees||{}, acc=d.accounts.slice().sort((a,b)=>(a.employee||'~').localeCompare(b.employee||'~')||a.name.localeCompare(b.name));
  const sel=$('dracc'), opts=[['*','All accounts ('+acc.length+')'],...acc.map(a=>[a.name,a.name])], sig=JSON.stringify(opts);
  if(sel.dataset.sig!==sig){sel.innerHTML=opts.map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join('');sel.dataset.sig=sig}
  if(!opts.some(o=>o[0]===DRA)){DRA='*';localStorage.setItem('drAcc','*')}sel.value=DRA;
  $('drnote').textContent='Updated '+d.now+' - closed trades only (open positions are on the first tab).';
  const ym=new Date().toISOString().slice(0,7), owner=a=>a.employee?esc(E[a.employee]||a.employee):'Direct';
  if(DRA!=='*'&&d.detail){const a=acc.find(x=>x.name===DRA)||{capital:0},h=d.detail;
    const mon=h.months.length?'<table><tr><th>Month</th><th class=n>Trades</th><th class=n>P&amp;L</th></tr>'+h.months.slice().reverse().map(m=>
      `<tr><td>${MN3[+m.month.slice(5)-1]} ${m.month.slice(0,4)}</td><td class=n>${m.n}</td><td class="n ${cls(m.pnl)}">${rs(m.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut>No history yet.</div>';
    const dl=h.days.length?'<table><tr><th>Date</th><th class=n>Trades</th><th class=n>P&amp;L</th></tr>'+h.days.slice().reverse().map(x=>
      `<tr><td>${esc(fday(x.day))}</td><td class=n>${x.n}</td><td class="n ${cls(x.pnl)}">${rs(x.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut>No history yet.</div>';
    const rec=h.recent.length?'<table><tr><th>Date</th><th>Position</th><th>Time</th><th class=n>Qty</th><th class=n>Buy</th><th class=n>Sell</th><th class=n>P&amp;L</th></tr>'+h.recent.map(o=>
      `<tr><td>${esc(fday(o.day))}</td><td>${esc(o.contract)}<div class=mut>${esc(o.strategy||'')}${o.reason?' - '+esc(o.reason):''}</div></td><td>${esc(o.t_in||'')}-${esc(o.t_out||'')}</td><td class=n>${o.qty}</td><td class=n>${px(o.buy)}</td><td class=n>${px(o.sell)}</td><td class="n ${cls(o.pnl)}">${rs(o.pnl)}</td></tr>`).join('')+'</table>':'<div class=mut>No trades yet.</div>';
    const last=h.days.at(-1);
    $('drbody').innerHTML=`<div class=grid>${KC(last?'Last day ('+fday(last.day)+')':'Last day',last?rsx(last.pnl):'-',last?last.n+' trade'+(last.n==1?'':'s'):'')}
      ${KC('This month',rsx((h.months.find(m=>m.month===ym)||{pnl:0}).pnl))}${KC('Since start',rsx(h.total),h.trades+' trades'+(h.since?' since '+fday(h.since):''))}
      ${KC('Return on capital',a.capital?`<span class=${cls(h.total)}>${(h.total/a.capital*100).toFixed(1)}%</span>`:'-',a.capital?'on '+rs(a.capital):'')}</div>
      <div class=card><div class=k>Daily P&amp;L - ${esc(DRA)}</div>${bars(h.days.slice(-60))}</div>
      <div class=grid style="grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))">
        <div class=card><div class=k>Day by day</div><div class=scroll style="max-height:420px;overflow-y:auto">${dl}</div></div>
        <div class=card><div class=k>Month by month</div><div class=scroll>${mon}</div></div></div>
      <div class=card style="margin-top:12px"><div class=k>Recent trades</div><div class=scroll style="max-height:480px;overflow-y:auto">${rec}</div></div>`;return}
  const days=d.days, tot=acc.reduce((s,a)=>s+a.total,0), mon=acc.reduce((s,a)=>s+a.month,0), nt=acc.reduce((s,a)=>s+a.trades,0), last=days.at(-1);
  const accT='<table><tr><th>Account</th><th>Owner</th><th class=n>Capital</th><th class=n>'+(last?esc(fday(last.day)):'Last day')+'</th><th class=n>This month</th><th class=n>Since start</th><th class=n>Return</th><th class=n>Trades</th></tr>'+
    acc.map(a=>{const ld=last?(last.per[a.name]||0):0;return `<tr style="cursor:pointer" onclick='drPick(${JSON.stringify(a.name)})' title="Open this account"><td><b>${esc(a.name)}</b></td><td>${owner(a)}</td><td class=n>${rs(a.capital)}</td>
      <td class="n ${cls(ld)}">${last&&a.name in last.per?rs(ld):'-'}</td><td class="n ${cls(a.month)}">${rs(a.month)}</td><td class="n ${cls(a.total)}">${rs(a.total)}</td>
      <td class="n ${cls(a.total)}">${a.capital?(a.total/a.capital*100).toFixed(1)+'%':'-'}</td><td class=n>${a.trades}</td></tr>`}).join('')+
    `<tr class=sub><td colspan=3>TOTAL</td><td class="n ${cls(last?last.pnl:0)}">${last?rs(last.pnl):'-'}</td><td class="n ${cls(mon)}">${rs(mon)}</td><td class="n ${cls(tot)}">${rs(tot)}</td><td></td><td class=n>${nt}</td></tr></table>`;
  if(DROPEN===null&&last)DROPEN=last.day;
  const dayL=days.length?days.slice().reverse().map(x=>{const per=acc.filter(a=>a.name in x.per);
    return `<details class="card own" ${DROPEN===x.day?'open':''} ontoggle="drDay('${x.day}',this)"><summary><div class=orow><div><span class=chev>&#9656;</span><b>${esc(fday(x.day))}</b>
      <div class=mut style="font-size:12px;margin:3px 0 0 18px">${x.n} trade${x.n==1?'':'s'} &middot; ${per.length} account${per.length==1?'':'s'}</div></div>
      <div class="v ${cls(x.pnl)}" style="font-size:17px">${rs(x.pnl)}</div></div></summary>
      <div class=scroll><table><tr><th>Account</th><th>Owner</th><th class=n>P&amp;L</th></tr>${per.map(a=>`<tr style="cursor:pointer" onclick='drPick(${JSON.stringify(a.name)})'><td>${esc(a.name)}</td><td>${owner(a)}</td><td class="n ${cls(x.per[a.name])}">${rs(x.per[a.name])}</td></tr>`).join('')}</table></div></details>`}).join(''):'<div class="card mut">No closed trades yet - results appear here as trades close.</div>';
  $('drbody').innerHTML=`<div class=grid>${KC(last?'Last day ('+fday(last.day)+')':'Last day',last?rsx(last.pnl):'-',last?last.n+' trades':'')}${KC('This month',rsx(mon))}
      ${KC('Since start',rsx(tot),nt+' trades')}${KC('Accounts',acc.length)}</div>
    <div class=card><div class=k>Daily P&amp;L - all accounts together</div>${bars(days.slice(-60))}</div>
    <div class=card style="margin-top:12px"><div class=k>Accounts <span class=mut style="font-weight:400">(tap one for its own day-by-day results)</span></div><div class=scroll>${accT}</div></div>
    <h2 style="margin-top:18px">Day by day</h2><div class=clients>${dayL}</div>
    <div class=mut style="font-size:12px;margin-top:10px">Paper accounts are simulated at the alert prices, after brokerage and charges. Past performance does not guarantee future results.</div>`}
// ---------------------------------------------------------------- tested results
const COL={'Trend Pullback':'#ff5b1f','Trend Rider 15m':'#ffb04d','Trending Expiry':'#2ee59d','Hero Zero':'#f472b6','Gamma Blast':'#60a5fa'};
const GRP={INDEX_INTRADAY:'Index options intraday',EXPIRY:'Expiry day'};
let BT=null, BF=Object.assign({g:'all',p:'2023',l:1},JSON.parse(localStorage.getItem('btF')||'{}'));
function tab(t){if(['enq','own','cls','brk'].includes(t)&&ROLE!=='admin')t='live';localStorage.setItem('dashTab',t);
  for(const k of ['live','own','cls','dr','bt','enq','brk']){$('t_'+k).className='tab'+(t===k?' on':'');$(k).style.display=t===k?'':'none'}
  if(t==='bt')loadBT();if(t==='dr')loadDR();if(t==='enq')loadEnq();if(t==='brk')loadBrk()}
// ---------------------------------------------------------------- broker gateways (admin only)
let BK=null;
async function loadBrk(){$('brkhead').innerHTML='<span class=mut>Loading...</span>';
  const r=await fetch('/dashboard/brokers',{credentials:'same-origin'});if(r.status==401||r.status==403){location.reload();return}
  BK=await r.json();renderBrk()}
async function brkAct(body,btn){if(btn){btn.disabled=true;btn.dataset.t=btn.textContent;btn.textContent='Working...'}
  try{const r=await fetch('/dashboard/brokers',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},body:JSON.stringify(body)});
    if(r.status==401){location.reload();return}const j=await r.json();if(j.error){alert(j.error);return null}return j}
  catch(e){alert('Network problem - try again.');return null}
  finally{if(btn){btn.disabled=false;btn.textContent=btn.dataset.t}}}
async function brkCreate(n,btn){if(!confirm('Create a broker gateway for '+n+'?\\nIt takes about 20 seconds. The login arrives on your Logins bot.'))return;
  const j=await brkAct({action:'create',client:n},btn);if(j){alert('Gateway ready: '+j.url+'\\nThe username and password are on your Logins bot.');loadBrk()}}
async function brkLink(n,i){const v=$('bl'+i).value;if(!v)return;if(await brkAct({action:'link',client:n,slug:v}))loadBrk()}
async function brkKey(n,i,btn){const v=$('bk'+i).value.trim();if(!v){alert('Paste the API key from the gateway first.');return}
  if(await brkAct({action:'key',client:n,apikey:v},btn)){$('bk'+i).value='';loadBrk()}}
async function brkTest(n,btn){const j=await brkAct({action:'test',client:n},btn);if(j)loadBrk()}
async function brkMode(n,m,btn){let confirmTxt='';
  const row=(BK&&BK.rows||[]).find(x=>x.name===n),onMain=row&&row.gateway&&!row.gateway.remote;
  if(m==='live'){confirmTxt=prompt('REAL ORDERS for '+n+' from the next signal, with real money.'+(onMain?'\\nThis account uses YOUR server IP 191.215.51.70 - allowed only for you and immediate family.':'')+'\\nType LIVE to confirm:');if(confirmTxt===null)return}
  else if(!confirm('Switch '+n+' back to paper? Open live trades still exit live.'))return;
  if(await brkAct({action:'mode',client:n,mode:m,confirm:confirmTxt},btn))loadBrk()}
async function brkRemote(n,i,btn){const v=$('br'+i).value.trim();if(!v){alert('Paste the address the installer showed (https://...).');return}
  if(!confirm('Link '+n+' to its own server '+v+' ?\\nThe saved API key and test are cleared - you save the new server\\'s key next.'))return;
  if(await brkAct({action:'remote',client:n,url:v},btn)){alert('Linked. Now open the server, set up the broker there, then Save key and Test connection here.');loadBrk()}}
async function brkRestart(slug,btn){const j=await brkAct({action:'restart',slug},btn);if(j)loadBrk()}
function renderBrk(){const d=BK;if(d.error){$('brkhead').innerHTML='<span class=dn>'+esc(d.error)+'</span>';return}
  const live=d.rows.filter(r=>r.mode==='live').length;
  $('brkhead').innerHTML=`<div class=row style="flex-wrap:wrap;gap:16px"><div><span class=k>System live switch</span> ${d.exec_mode==='live'?'<b class=up>ON</b>':'<b class=dn>OFF</b> <span class=mut>(no account can trade live)</span>'}</div>
    <div><span class=k>Accounts live</span> <b>${live}</b> of ${d.rows.length}</div>
    <div><span class=k>Gateways</span> <b>${d.gateways.length}</b> of ${d.max??'?'}</div>
    <div><span class=k>Server memory free</span> <b>${d.free_mb??'?'} MB</b> <span class=mut>(a gateway needs ~650 MB)</span></div></div>
    ${d.gw_error?`<div class=dn style="margin-top:6px">Gateway helper: ${esc(d.gw_error)}</div>`:''}`;
  $('brklist').innerHTML=d.rows.map((r,i)=>{const g=r.gateway,t=r.test;
    const today=new Date().toISOString().slice(0,10);
    const tline=!t?'<span class=mut>not tested</span>':t.ok?`<span class=up>&#10004; connected</span> <span class=mut>cash ${t.cash!=null?rs(+t.cash):'?'} &middot; ${esc(t.at)}</span>`
      :`<span class=dn>&#10008; ${esc(t.error||'failed')}</span> <span class=mut>&middot; ${esc(t.at)}</span>`;
    const gw=g&&g.remote?`<a class="btn small" href="${esc(g.url)}" target="_blank" rel="noopener">Open gateway &#8599;</a>
        <span class=up>own server</span> <span class=mut>${esc(g.url)}</span>`
      :g?`<a class="btn small" href="${esc(g.url)}" target="_blank" rel="noopener">Open gateway &#8599;</a>
        <span class=${g.running?'up':'dn'}>${g.running?'running':'stopped'}</span> <span class=mut>${esc(g.url)}</span>
        ${g.running?'':`<button class="btn small" onclick="brkRestart('${esc(g.slug)}',this)">Restart</button>`}
        <div class=mut style="font-size:12px;margin-top:4px">On this server: orders use IP 191.215.51.70 - for you and immediate family only.</div>`
      :`<button class="btn small on" onclick="brkCreate('${esc(r.name)}',this)">Create gateway</button>
        ${d.free_gateways.length?`<span class=mut>or link</span> <select id=bl${i} onchange="brkLink('${esc(r.name)}',${i})"><option value="">existing...</option>${d.free_gateways.map(x=>`<option value="${esc(x.slug)}">${esc(x.slug)} (${esc(x.url)})</option>`).join('')}</select>`:''}`;
    const key=g?`<div class=erow><span class=k>API key</span><span>${r.has_key?'<span class=up>saved</span> ':''}<input id=bk${i} type=password autocomplete=off placeholder="${r.has_key?'paste a new key to replace':'paste the OpenAlgo API key'}" style="width:230px">
        <button class="btn small" onclick="brkKey('${esc(r.name)}',${i},this)">Save key</button></span></div>`:'';
    const test=g&&r.has_key?`<div class=erow><span class=k>Connection</span><span>${tline} <button class="btn small" onclick="brkTest('${esc(r.name)}',this)">Test connection</button></span></div>`:'';
    const own=r.mode!=='live'&&!r.open?`<div class=erow><span class=k>Own server</span><span><input id=br${i} autocomplete=off placeholder="${g&&g.remote?'new address to replace it':'https://... from the installer'}" style="width:230px">
        <button class="btn small" onclick="brkRemote('${esc(r.name)}',${i},this)">Link server</button></span></div>`:'';
    const canLive=g&&r.has_key&&t&&t.ok&&(t.at||'').slice(0,10)===today&&d.exec_mode==='live';
    const mode=r.mode==='live'?`<button class="btn small" onclick="brkMode('${esc(r.name)}','paper',this)">Back to paper</button>`
      :`<button class="btn small red" ${canLive?'':'disabled title="Needs: gateway, saved key, a successful test today, and the system live switch ON"'} onclick="brkMode('${esc(r.name)}','live',this)">Go LIVE</button>`;
    return `<div class="card ccard ${r.mode==='live'?'s-loss':'s-active'}"><div class=row><div><b style="font-size:16px">${esc(r.name)}</b>
      <span class="badge ${r.mode==='live'?'live':'paper'}">${r.mode==='live'?'LIVE':'PAPER'}</span>
      <span class=mut>${esc(r.broker||'')}${r.owner?' &middot; owner '+esc(r.owner):' &middot; direct'} &middot; ${rs(+r.capital||0)}${r.open?' &middot; <b>'+r.open+' open</b>':''}</span></div>${mode}</div>
      <div class=erow><span class=k>Gateway</span><span>${gw}</span></div>${own}${key}${test}</div>`}).join('')||'<div class="card mut">No accounts.</div>'}
// ---------------------------------------------------------------- enquiries (admin only)
let EQ=[], EF=localStorage.getItem('enqFilter')||'new';
const ESL={'new':'New','contacted':'Contacted','not interested':'Not interested'};
async function loadEnq(){const r=await fetch('/dashboard/enquiries',{credentials:'same-origin'});
  if(r.status==401){location.reload();return}const j=await r.json();EQ=j.items||[];renderEnq()}
async function enqAct(id,action){if(action==='delete'&&!confirm('Delete this enquiry for good?'))return;
  const r=await fetch('/dashboard/enquiries',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Dash':'1'},
    body:JSON.stringify({id,action})});if(r.status==401){location.reload();return}const j=await r.json();
  if(j.error){alert(j.error);return}EQ=j.items||[];renderEnq();load()}
function enqFilter(f){EF=f;localStorage.setItem('enqFilter',f);renderEnq()}
function renderEnq(){
  const n=s=>EQ.filter(e=>e.status===s).length;
  $('efil').innerHTML=[['new','New',n('new')],['contacted','Contacted',n('contacted')],['not interested','Not interested',n('not interested')],['all','All',EQ.length]]
    .map(([k,l,c])=>`<button class="btn small${EF===k?' on':''}" onclick="enqFilter('${k}')">${l} (${c})</button>`).join(' ');
  const rows=EF==='all'?EQ:EQ.filter(e=>e.status===EF);
  if(!rows.length){$('elist').innerHTML=`<div class="card mut">${EQ.length?'Nothing here.':'No enquiries yet - they appear here as soon as someone fills the form on the website.'}</div>`;return}
  $('elist').innerHTML=rows.map(e=>{const d=new Date(e.time);
    const when=isNaN(d)?esc(e.time):d.getDate()+' '+MN3[d.getMonth()]+' '+d.getFullYear()+', '+d.toLocaleTimeString('en-IN',{hour:'2-digit',minute:'2-digit'});
    const sc=e.status==='new'?'s-active':e.status==='contacted'?'s-stopped':'s-loss';
    const line=(k,v)=>v?`<div class=erow><span class=k>${k}</span><span>${esc(v)}</span></div>`:'';
    return `<div class="card ccard ${sc}"><div class=row><div><b style="font-size:16px">${esc(e.name)}</b>
      <span class="badge ${e.status==='new'?'paper':''}">${ESL[e.status]||esc(e.status)}</span></div><span class=mut style="font-size:12px">${when}</span></div>
      <div class=ebtns><a class="btn small on" href="tel:+91${esc(e.mobile)}">&#128222; +91 ${esc(e.mobile)}</a>
      <a class="btn small" style="color:#22e39a" href="https://wa.me/91${esc(e.mobile)}" target="_blank" rel="noopener">WhatsApp</a>
      ${e.email?`<a class="btn small" href="mailto:${esc(e.email)}">&#9993; ${esc(e.email)}</a>`:''}</div>
      ${line('City',e.city)}${line('Address',e.address)}${line('Capital',e.capital)}${line('Message',e.message)}
      <div class=ebtns style="margin-top:10px">${Object.keys(ESL).filter(s=>s!==e.status).map(s=>
        `<button class="btn small" onclick="enqAct('${e.id}','${s}')">Mark ${ESL[s].toLowerCase()}</button>`).join('')}
        <button class="btn small" style="color:#ff5577" onclick="enqAct('${e.id}','delete')">Delete</button></div></div>`}).join('')}
async function loadBT(){if(BT){renderBT();return}$('btsum').innerHTML='<div class=mut>loading...</div>';
  const r=await fetch('/dashboard/backtest',{credentials:'same-origin'});if(r.status==401){location.reload();return}
  const j=await r.json();if(j.error){$('btsum').innerHTML='<div class=warn>'+esc(j.error)+'</div>';return}
  BT=j;$('fs').innerHTML='<option value="">All strategies</option>'+BT.strategies.map(s=>`<option>${esc(s.name)}</option>`).join('');renderBT()}
function setBF(k,v){BF[k]=v;localStorage.setItem('btF',JSON.stringify(BF));renderBT()}
function btns(id,k,opts){$(id).innerHTML=opts.map(([v,t])=>`<button class="btn small${BF[k]==v?' on':''}" onclick='setBF(${JSON.stringify(k)},${JSON.stringify(v)})'>${t}</button>`).join('')}
function stats(tr){const n=tr.length,w=tr.filter(t=>t.p>0),gw=w.reduce((a,t)=>a+t.p,0),gl=-tr.filter(t=>t.p<0).reduce((a,t)=>a+t.p,0);
  let cum=0,peak=0,dd=0;const days={};for(const t of tr)days[t.d]=(days[t.d]||0)+t.p;
  for(const d of Object.keys(days).sort()){cum+=days[d];peak=Math.max(peak,cum);dd=Math.min(dd,cum-peak)}
  const mon={};for(const t of tr){const m=t.d.slice(0,7);mon[m]=(mon[m]||0)+t.p}const mv=Object.values(mon);
  return{n,net:gw-gl,win:n?w.length/n*100:0,pf:gl?gw/gl:null,avg:n?(gw-gl)/n:0,dd,best:n?Math.max(...tr.map(t=>t.p)):0,
    worst:n?Math.min(...tr.map(t=>t.p)):0,mplus:mv.filter(x=>x>0).length,mn:mv.length,from:n?tr[0].d:'',to:n?tr[n-1].d:''}}
function renderBT(){
  const L=+BF.l, last=BT.strategies.reduce((a,s)=>s.trades.length&&s.trades.at(-1).d>a?s.trades.at(-1).d:a,'');
  const y1=new Date(last);y1.setFullYear(y1.getFullYear()-1);const y1s=y1.toISOString().slice(0,10);
  const from={all:'',2023:'2023-01-01',y1:y1s,ytd:last.slice(0,4)+'-01-01'}[BF.p]??'';
  btns('fg','g',[['all','Intraday + Expiry'],['INDEX_INTRADAY','Index intraday'],['EXPIRY','Expiry day']]);
  btns('fp','p',[['2023','2023 - now (all tested)'],['all','Full history'],['y1','Last 12 months'],['ytd','This year']]);
  btns('fl','l',[[1,'1'],[2,'2'],[4,'4'],[8,'8']]);
  $('btnote').textContent=`${BT.note} Lots: ${L} per trade (P&L x ${L}). Data up to ${last}; built ${BT.made}.`;
  const S=BT.strategies.filter(s=>BF.g==='all'||s.group===BF.g).map(s=>({...s,tr:s.trades.filter(t=>t.d>=from).map(t=>({...t,p:t.p*L,st:s.name}))}));
  const all=S.flatMap(s=>s.tr).sort((a,b)=>a.d<b.d?-1:a.d>b.d?1:a.ti<b.ti?-1:1), T=stats(all);
  $('btsum').innerHTML=[['Net P&amp;L',`<span class=${cls(T.net)}>${rs(T.net)}</span>`],['Trades',T.n],['Win rate',T.win.toFixed(1)+'%'],
    ['Profit factor',T.pf?T.pf.toFixed(2):'-'],['Worst drawdown',`<span class=dn>${rs(T.dd)}</span>`],
    ['Profitable months',`${T.mplus} / ${T.mn}`]].map(([k,v])=>`<div class=card><div class=k>${k}</div><div class=v>${v}</div></div>`).join('');
  chart(S,all);
  // by strategy
  let h='<table><tr><th>Strategy</th><th>Tested</th><th class=n>Trades</th><th class=n>Win %</th><th class=n>Net P&amp;L</th><th class=n>PF</th><th class=n>Avg / trade</th><th class=n>Worst DD</th><th class=n>Best</th><th class=n>Worst</th></tr>';
  for(const g of [...new Set(S.map(s=>s.group))]){const gs=S.filter(s=>s.group===g);h+=`<tr class=grp><td colspan=10>${esc(GRP[g]||g)}</td></tr>`;
    for(const s of gs){const x=stats(s.tr);h+=`<tr><td><i style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${COL[s.name]||'#888'};margin-right:6px"></i>${esc(s.name)}</td>
      <td class=mut>${x.from.slice(0,7)} - ${x.to.slice(0,7)}</td><td class=n>${x.n}</td><td class=n>${x.win.toFixed(1)}</td><td class="n ${cls(x.net)}">${rs(x.net)}</td>
      <td class=n>${x.pf?x.pf.toFixed(2):'-'}</td><td class="n ${cls(x.avg)}">${rs(x.avg)}</td><td class="n dn">${rs(x.dd)}</td><td class="n up">${rs(x.best)}</td><td class="n dn">${rs(x.worst)}</td></tr>`}
    if(gs.length>1){const x=stats(gs.flatMap(s=>s.tr).sort((a,b)=>a.d<b.d?-1:1));h+=`<tr class=sub><td colspan=2>Subtotal</td><td class=n>${x.n}</td><td class=n>${x.win.toFixed(1)}</td>
      <td class="n ${cls(x.net)}">${rs(x.net)}</td><td class=n>${x.pf?x.pf.toFixed(2):'-'}</td><td class=n>${rs(x.avg)}</td><td class="n dn">${rs(x.dd)}</td><td colspan=2></td></tr>`}}
  $('bttab').innerHTML=h+`<tr class=sub><td colspan=2>TOTAL</td><td class=n>${T.n}</td><td class=n>${T.win.toFixed(1)}</td><td class="n ${cls(T.net)}">${rs(T.net)}</td>
    <td class=n>${T.pf?T.pf.toFixed(2):'-'}</td><td class=n>${rs(T.avg)}</td><td class="n dn">${rs(T.dd)}</td><td colspan=2></td></tr></table>`;
  // yearly and monthly: one column per strategy
  const per=(key)=>{const rows={};for(const s of S)for(const t of s.tr){const k=key(t);rows[k]=rows[k]||{};rows[k][s.name]=(rows[k][s.name]||0)+t.p}return rows};
  const grid=(rows,label,order)=>{let g=`<table><tr><th>${label}</th>`+S.map(s=>`<th class=n>${esc(s.name)}</th>`).join('')+'<th class=n>Total</th></tr>';
    for(const k of order(Object.keys(rows))){const r=rows[k],tot=Object.values(r).reduce((a,b)=>a+b,0);
      g+=`<tr><td>${esc(k)}</td>`+S.map(s=>r[s.name]==null?'<td class="n mut">-</td>':`<td class="n ${cls(r[s.name])}">${rs(r[s.name])}</td>`).join('')+`<td class="n ${cls(tot)}"><b>${rs(tot)}</b></td></tr>`}
    return g+'</table>'};
  $('btyear').innerHTML=grid(per(t=>t.d.slice(0,4)),'Year',k=>k.sort());
  const MN=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const mrows=per(t=>t.d.slice(0,7)),mr={};for(const k of Object.keys(mrows))mr[MN[+k.slice(5)-1]+' '+k.slice(0,4)]=mrows[k];
  const mkey=k=>k.slice(-4)+String(MN.indexOf(k.slice(0,3))).padStart(2,'0');
  $('btmon').innerHTML=grid(mr,'Month',k=>k.sort((a,b)=>mkey(a)<mkey(b)?1:-1));
  // latest trades
  const ft=$('fs').value, lt=all.filter(t=>!ft||t.st===ft).slice(-40).reverse();
  $('bttr').innerHTML='<table><tr><th>Date</th><th>Strategy</th><th>Contract</th><th>In</th><th>Out</th><th class=n>Buy</th><th class=n>Sell</th><th class=n>Qty</th><th class=n>P&amp;L</th></tr>'+
    lt.map(t=>`<tr><td>${esc(t.d)}</td><td>${esc(t.st)}</td><td>${esc(t.ix)} ${esc(t.c)}</td><td>${esc(t.ti)}</td><td>${esc(t.to)}${t.why?' <span class=mut>'+esc(t.why)+'</span>':''}</td>
    <td class=n>${px(t.b)}</td><td class=n>${px(t.s)}</td><td class=n>${t.q*L}</td><td class="n ${cls(t.p)}">${rs(t.p)}</td></tr>`).join('')+'</table>'}
function chart(S,all){
  if(!all.length){$('btchart').innerHTML='<div class=mut>No trades in this period.</div>';$('btleg').innerHTML='';return}
  const W=1000,H=260,pl=64,pr=10,pt=10,pb=24, d0=new Date(all[0].d), d1=new Date(all.at(-1).d), span=Math.max(1,d1-d0);
  const series=S.filter(s=>s.tr.length).map(s=>({n:s.name,c:COL[s.name]||'#888',tr:s.tr}));
  if(series.length>1)series.push({n:'Total',c:'#ffffff',tr:all,w:2.8});
  const pts=ser=>{let c=0;const p=[[d0,0]];for(const t of ser.tr){c+=t.p;p.push([new Date(t.d),c])}return p};
  const P=series.map(s=>({...s,p:pts(s)})), vals=P.flatMap(s=>s.p.map(q=>q[1])), lo=Math.min(0,...vals), hi=Math.max(0,...vals)||1;
  const X=d=>pl+(d-d0)/span*(W-pl-pr), Y=v=>pt+(hi-v)/(hi-lo||1)*(H-pt-pb);
  let g='';for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4;g+=`<line x1=${pl} x2=${W-pr} y1=${Y(v)} y2=${Y(v)} stroke="#1c1c20"/><text x=${pl-6} y=${Y(v)+4} text-anchor=end>${rs(v)}</text>`}
  g+=`<line x1=${pl} x2=${W-pr} y1=${Y(0)} y2=${Y(0)} stroke="#3f3f46"/>`;
  for(let y=d0.getFullYear()+1;y<=d1.getFullYear();y++){const x=X(new Date(y+'-01-01'));g+=`<line x1=${x} x2=${x} y1=${pt} y2=${H-pb} stroke="#1c1c20"/><text x=${x+3} y=${H-8}>${y}</text>`}
  const tot=P.at(-1);g='<defs><linearGradient id="ga" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ff5b1f" stop-opacity="0.32"/><stop offset="1" stop-color="#ff5b1f" stop-opacity="0"/></linearGradient></defs>'+g+
    `<polygon fill="url(#ga)" points="${X(tot.p[0][0])},${Y(0)} ${tot.p.map(q=>X(q[0]).toFixed(1)+','+Y(q[1]).toFixed(1)).join(' ')} ${X(tot.p.at(-1)[0])},${Y(0)}"/>`;
  for(const s of P)g+=`<polyline fill=none stroke="${s.c}" stroke-width="${s.w||1.6}" points="${s.p.map(q=>X(q[0]).toFixed(1)+','+Y(q[1]).toFixed(1)).join(' ')}"/>`;
  $('btchart').innerHTML=`<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${g}</svg>`;
  $('btleg').innerHTML=P.map(s=>`<span><i style="background:${s.c}"></i>${esc(s.n)} ${rs(s.p.at(-1)[1])}</span>`).join('')}
// ---------------------------------------------------------------- side panel (all logins)
let MK=null, MVT=localStorage.getItem('mvTab')||'g';
const ago=ts=>{const m=Math.max(0,Math.round((Date.now()/1000-ts)/60));return m<1?'just now':m<60?m+' min ago':m<1440?Math.round(m/60)+' h ago':Math.round(m/1440)+' d ago'};
function mvTab(t){MVT=t;localStorage.setItem('mvTab',t);renderMK()}
async function loadMK(){let r;try{r=await fetch('/dashboard/market',{credentials:'same-origin'})}catch(_){return}if(!r.ok)return;MK=await r.json();renderMK()}
function renderMK(){const d=MK;if(!d)return;
  const ix=(d.indices&&d.indices.items)||[];
  $('mkas').innerHTML=d.indices&&d.indices.asof?(d.indices.open?'<span class=dot style="background:#2ee59d;width:7px;height:7px"></span>live':'closed &middot; '+esc(d.indices.asof)):'';
  $('mkidx').innerHTML=ix.length?ix.map(i=>`<div class=mrow><b>${esc(i.name)}</b><span class=n>${px(i.last)} <span class="chg ${cls(i.pct)}">${i.pct>0?'+':''}${i.pct.toFixed(2)}%</span></span></div>`).join(''):'<div class=mut style="font-size:13px">No index data yet (Kite login needed).</div>';
  const m=d.movers;$('mvg').className='btn small'+(MVT==='g'?' on':'');$('mvl').className='btn small'+(MVT==='l'?' on':'');
  if($('mvsub'))$('mvsub').textContent=m&&m.src==='close'?'(NIFTY 200, '+m.asof+' close)':'(NIFTY 200)';
  if(m){$('mkbr').innerHTML=`<span class=up>${m.adv}&#9650;</span> <span class=dn>${m.dec}&#9660;</span>`;
    const L=MVT==='g'?m.gainers:m.losers,mx=Math.max(1,...L.map(x=>Math.abs(x.c)));
    $('mkmov').innerHTML=L.map(x=>`<div class=mrow style="display:block"><div style="display:flex;justify-content:space-between;align-items:center"><b>${esc(x.s)}</b><span class=n>${px(x.p)} <span class="chg ${cls(x.c)}">${x.c>0?'+':''}${x.c.toFixed(2)}%</span></span></div>
      <div class=mbar><i style="width:${(Math.abs(x.c)/mx*100).toFixed(0)}%;background:${x.c>=0?'#0c8048':'#aa162c'}"></i></div></div>`).join('')+`<div class=mut style="font-size:11px;margin-top:6px">${m.src==='close'?'NSE closing prices of '+esc(m.asof)+' - live after the next Kite login':'live &middot; as of '+esc(m.asof)}</div>`}
  else{$('mkbr').innerHTML='';$('mkmov').innerHTML='<div class=mut style="font-size:13px;margin-top:6px">Shows after the next Kite login.</div>'}
  const now=d.now||Date.now()/1000, EV=d.events||[], T0=new Date((d.today||new Date().toISOString().slice(0,10))+'T00:00');
  const WD=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'], TAG={holiday:'HOLIDAY',expiry:'EXPIRY',special:'SPECIAL'};
  $('mkev').innerHTML=EV.length?EV.map(e=>{const dd=new Date(e.d+'T00:00'),n=Math.round((dd-T0)/864e5);
    const w=n===0?'<span class=soon>Today</span>':n===1?'<span class=soon>Tomorrow</span>':'in '+n+' days';
    return `<div class="ev ${esc(e.k)}"><div class=evd><small>${WD[dd.getDay()]}</small><b>${dd.getDate()}</b><small>${MN3[dd.getMonth()]}</small></div>
      <div><span class=evt>${TAG[e.k]||''}</span>${esc(e.t)}<span class=when>${w}</span></div></div>`}).join(''):'<div class=mut style="font-size:13px;margin-top:4px">No events in the next 6 weeks.</div>';
  const N=d.news||[];
  $('mknews').innerHTML=N.length?N.slice(0,15).map(n=>`<a href="${esc(n.u)}" target="_blank" rel="noopener noreferrer">${n.ts&&now-n.ts<3600?'<span class=new>NEW</span>':''}${esc(n.t)}<small>${esc(n.src)}${n.ts?' &middot; '+ago(n.ts):''}</small></a>`).join(''):'<div class=mut style="font-size:13px">No news right now.</div>'}
loadMK();setInterval(loadMK,60000);
if('serviceWorker' in navigator&&location.protocol==='https:')navigator.serviceWorker.register('/dashboard/sw.js',{scope:'/dashboard'}).catch(()=>{});
load();setInterval(load,5000);if(localStorage.getItem('dashTab')==='bt')tab('bt');
</script></body></html>"""
