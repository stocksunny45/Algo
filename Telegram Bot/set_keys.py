"""Puts your secret keys into the .env file. Run:  python set_keys.py
It asks for each key (paste with right-click or Ctrl+V). Press Enter to keep the current value."""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, ".env")
KEYS = [("TELEGRAM_BOT_TOKEN", "Telegram bot token from @BotFather"),
        ("TELEGRAM_CHAT_ID", "Your Telegram chat id (from get_chat_id.py)"),
        ("KITE_API_KEY", "Kite Connect API key"),
        ("KITE_API_SECRET", "Kite Connect API secret")]

if not os.path.exists(ENV):
    with open(os.path.join(HERE, ".env.example"), encoding="utf-8-sig") as f:
        open(ENV, "w", encoding="utf-8").write(f.read())
lines = open(ENV, encoding="utf-8-sig").read().splitlines()


def current(k):
    for ln in lines:
        if ln.strip().startswith(k + "="):
            return ln.split("=", 1)[1].strip()
    return ""


print("Paste each value (right-click or Ctrl+V) and press Enter. Just Enter = keep as it is.\n")
for k, label in KEYS:
    have = "already set" if current(k) else "empty"
    v = input(f"{label} [{have}]: ").strip().strip('"').strip("'")
    if not v:
        continue
    for i, ln in enumerate(lines):
        if ln.strip().startswith(k + "="):
            lines[i] = f"{k}={v}"; break
    else:
        lines.append(f"{k}={v}")
    print(f"   {k} saved ({len(v)} characters)")
if not current("TELEGRAM_BOT_TOKEN") and not any(l.startswith("TELEGRAM_BOT_TOKEN=") and len(l) > 20 for l in lines):
    print("\n!! The bot token is still empty - run this again and paste it.")
open(ENV, "w", encoding="utf-8").write("\n".join(lines) + "\n")
print("\nDone - .env updated. You can close this window.")
input("Press Enter to close...")
