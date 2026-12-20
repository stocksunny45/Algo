"""Dashboard logins: admin, portfolio owners and clients. Kept in <data_dir>/users.json (chmod 600) with scrypt-hashed
passwords - the file never holds a password itself.

Roles
  admin     everything (all clients, Exit ALL, tested results). "admin" + DASHBOARD_PASSWORD from .env always works too.
  owner     portfolio owner: only the clients whose "portfolio_owner" in clients.json is this username; can Stop/Start them.
  client    only its own account ("client" = the client's name in clients.json); view only.

Manage on the server (run as the bot user, in /opt/alertbot):
  venv/bin/python users.py list
  venv/bin/python users.py add arjun owner --name "Arjun"
  venv/bin/python users.py add ravi client --name "Ravi Kumar" --client "Ravi Kumar"
  venv/bin/python users.py reset arjun          new password
  venv/bin/python users.py disable arjun        / enable arjun / delete arjun
A new password is sent to the owner's Telegram chat (add --print to show it on the screen instead)."""
import os, sys, json, hmac, hashlib, secrets, argparse

ROLES = ("admin", "owner", "client")
ROLE_LABEL = {"admin": "admin", "owner": "portfolio owner", "client": "client"}
LOGIN_URL = "https://momemtumhunt.com/dashboard"
APP_URL = "https://momemtumhunt.com/download/MomemtumHunt.apk"
_ALPHA = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"     # no 0/O, 1/l/I


def new_password():
    return "-".join("".join(secrets.choice(_ALPHA) for _ in range(4)) for _ in range(3))


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_pw(pw, stored):
    try:
        kind, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except (ValueError, AttributeError):
        return False


class Users:
    def __init__(self, path):
        self.path, self._mt, self.users = path, None, {}

    def reload(self):
        try:
            mt = os.path.getmtime(self.path)
        except OSError:
            self._mt, self.users = None, {}
            return self.users
        if mt != self._mt:
            try:
                raw = json.load(open(self.path, encoding="utf-8")).get("users", [])
                for u in raw:
                    if u.get("role") == "employee":           # older name of the owner role
                        u["role"] = "owner"
                self.users = {str(u["username"]).lower(): u for u in raw
                              if u.get("username") and u.get("role") in ROLES and u.get("password")}
            except Exception:
                self.users = {}
            self._mt = mt
        return self.users

    def get(self, username):
        return self.reload().get(str(username or "").strip().lower())

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"users": list(self.users.values())}, f, indent=1)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
            if hasattr(os, "geteuid") and os.geteuid() == 0:     # run as root: give it to the bot's user (owner of the folder)
                d = os.stat(os.path.dirname(os.path.abspath(self.path)))
                os.chown(self.path, d.st_uid, d.st_gid)
        except OSError:
            pass
        self._mt = None


def _send_telegram(cfg, text):
    import urllib.request, urllib.parse
    # the separate "Logins" bot (/loginbot) when it is connected, else the main bot
    tries = []
    if cfg.get("login_bot_token") and cfg.get("login_chat_id"):
        tries.append((cfg["login_bot_token"], cfg["login_chat_id"]))
    tries.append((cfg["bot_token"], cfg["chat_id"]))
    for tok, chat in tries:
        data = urllib.parse.urlencode(dict(chat_id=chat, text=text, parse_mode="HTML")).encode()
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15) as r:
                if json.load(r).get("ok"):
                    return True
        except Exception as ex:
            print("telegram send:", type(ex).__name__)
    return False


def main(argv=None):
    from config import load_config
    cfg = load_config()
    ap = argparse.ArgumentParser(description="Dashboard logins")
    ap.add_argument("cmd", choices=["list", "add", "reset", "disable", "enable", "delete"])
    ap.add_argument("username", nargs="?")
    ap.add_argument("role", nargs="?", choices=ROLES)
    ap.add_argument("--name", default="")
    ap.add_argument("--client", default="", help="client name in clients.json (role client)")
    ap.add_argument("--print", action="store_true", help="show the new password here instead of Telegram")
    a = ap.parse_args(argv)
    U = Users(os.path.join(cfg["data_dir"], "users.json"))
    U.reload()
    if a.cmd == "list":
        for u in U.users.values():
            print(f"{u['username']:<16} {u['role']:<9} {u.get('name', ''):<22} "
                  f"{('client: ' + u['client']) if u.get('client') else '':<28} {'DISABLED' if u.get('disabled') else ''}")
        print(f"{len(U.users)} users")
        return
    if not a.username:
        ap.error("username needed")
    key = a.username.strip().lower()
    if not key.replace("_", "").replace(".", "").isalnum():
        ap.error("username: letters, digits, . and _ only")
    if a.cmd == "add":
        if key in U.users:
            ap.error(f"{key} exists - use reset")
        if not a.role:
            ap.error("role needed: admin, owner or client")
        if a.role == "client" and not a.client:
            ap.error("--client \"<name in clients.json>\" needed for a client login")
        U.users[key] = dict(username=key, role=a.role, name=a.name or a.username, client=a.client.strip(),
                            password="", disabled=False)
    u = U.users.get(key)
    if not u:
        ap.error(f"no user {key}")
    pw = None
    if a.cmd in ("add", "reset"):
        pw = new_password()
        u["password"] = hash_pw(pw)
    elif a.cmd in ("disable", "enable"):
        u["disabled"] = a.cmd == "disable"
    elif a.cmd == "delete":
        U.users.pop(key)
    U.save()
    print(f"{a.cmd}: {key} done")
    if pw:
        if a.print:
            print("password:", pw)
        else:
            import html
            who = html.escape(u.get("name") or key)
            # 1) a note for you, 2) a ready-to-forward message for that person (long-press -> Forward)
            ok = _send_telegram(cfg, f"\U0001F511 <b>New password</b> for {who} ({ROLE_LABEL[u['role']]}).\n"
                                     "Forward the next message to that person only.")
            ok = _send_telegram(cfg, f"<b>Momemtum Hunt - your dashboard login</b>\n"
                                     f"Hello {who},\n\n"
                                     f"\U0001F310 Login: {LOGIN_URL}\n"
                                     f"\U0001F464 Username: <code>{key}</code>\n"
                                     f"\U0001F512 Password: <code>{pw}</code>\n\n"
                                     f"\U0001F4F1 Android app: {APP_URL} (open it, tap Login)\n"
                                     "\U0001F34E iPhone: open the login link in Safari, Share, Add to Home Screen\n\n"
                                     "After you log in, tap <b>Change password</b> at the top to set your own password. "
                                     "Do not share your login with anyone.") and ok
            print("password sent to your Telegram" if ok else "Telegram send FAILED - run again with --print")


if __name__ == "__main__":
    sys.exit(main())
