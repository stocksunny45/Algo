"""One-click setup: copy the bot token in Telegram (click it), then run this (double-click "Save Telegram Token" on
the Desktop). It takes the token from the clipboard, saves it in .env, finds your chat id and sends a test message.
The token is never shown on screen."""
import os, re, json, subprocess, urllib.request, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, ".env")


def clipboard():
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True, text=True)
    return (r.stdout or "").strip()


def set_env(key, value):
    if not os.path.exists(ENV):
        open(ENV, "w", encoding="utf-8").write(open(os.path.join(HERE, ".env.example"), encoding="utf-8-sig").read())
    lines = open(ENV, encoding="utf-8-sig").read().splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith(key + "="):
            lines[i] = f"{key}={value}"; break
    else:
        lines.append(f"{key}={value}")
    open(ENV, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def get_env(key):
    if not os.path.exists(ENV):
        return ""
    for ln in open(ENV, encoding="utf-8-sig").read().splitlines():
        if ln.strip().startswith(key + "="):
            return ln.split("=", 1)[1].strip()
    return ""


def api(tok, method, **params):
    url = f"https://api.telegram.org/bot{tok}/{method}"
    data = urllib.parse.urlencode(params).encode() if params else None
    with urllib.request.urlopen(url, data=data, timeout=20) as r:
        return json.load(r)


def main():
    input("SUNNY ALERTS SETUP\n\nCopy the token first (blue Copy button in Telegram), then PRESS ENTER to save it... ")
    m = re.search(r"\d{6,12}:[A-Za-z0-9_-]{30,}", clipboard())
    if m:
        tok = m.group(0)
        set_env("TELEGRAM_BOT_TOKEN", tok)
        print("[OK] Bot token saved.")
    else:
        tok = get_env("TELEGRAM_BOT_TOKEN")
        if not tok:
            print("[!!] No token found in the clipboard.\n"
                  "     In Telegram open BotFather, click the long code under 'Use this token to access the HTTP API'\n"
                  "     (Telegram says 'Copied'), then run this again.")
            return
        print("[OK] Bot token already saved.")
    try:
        me = api(tok, "getMe")["result"]
        print(f"[OK] Connected to your bot @{me['username']}.")
    except Exception:
        print("[!!] Telegram did not accept the token. Copy it again from BotFather and run this again.")
        return
    chat = get_env("TELEGRAM_CHAT_ID")
    if not chat:
        ups = api(tok, "getUpdates").get("result", [])
        ids = [u.get("message", {}).get("chat", {}).get("id") for u in ups]
        ids = [i for i in ids if i and i > 0]
        if not ids:
            print(f"[..] Almost done: open your bot @{me['username']} in Telegram, tap START (or send 'hi'),\n"
                  "     then run this again.")
            return
        chat = str(ids[-1]); set_env("TELEGRAM_CHAT_ID", chat)
        print("[OK] Your chat id saved.")
    api(tok, "sendMessage", chat_id=chat, text="Sunny Alerts is connected. Trade alerts will come here.")
    print("[OK] Test message sent - check Telegram on your phone.\n\nTelegram part is DONE.")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print("[!!] Something went wrong:", type(ex).__name__, "- check the internet and run this again.")
    input("\nPress Enter to close...")
