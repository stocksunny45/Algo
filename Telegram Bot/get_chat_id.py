"""Prints your Telegram chat id. First send any message (e.g. "hi") to your bot in Telegram, then run:
    python3 get_chat_id.py"""
import json, urllib.request
from config import load_config

tok = load_config(require_secrets=False)["bot_token"]
if not tok:
    raise SystemExit("Put TELEGRAM_BOT_TOKEN in .env first.")
with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=20) as r:
    res = json.load(r).get("result", [])
chats = {}
for u in res:
    m = u.get("message") or u.get("edited_message") or {}
    c = m.get("chat", {})
    if c:
        chats[c["id"]] = c.get("first_name") or c.get("title") or ""
if not chats:
    print("No messages found. Send 'hi' to your bot in Telegram, wait 5 seconds, and run this again.")
for cid, name in chats.items():
    if cid < 0:
        print(f"{cid}    (group '{name}' - use it for one of the TELEGRAM_CHAT_... group lines)")
    else:
        print(f"TELEGRAM_CHAT_ID={cid}    ({name})")
