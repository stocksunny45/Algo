"""Saves the Kite Connect API key and API secret into .env from the clipboard (values are never shown).
Step 1: copy the API key, press Enter.  Step 2: copy the API secret, press Enter."""
import re
from save_token import clipboard, set_env, get_env


def grab(label, key, pattern):
    while True:
        input(f"\nCopy the {label} in Chrome, then PRESS ENTER here... ")
        m = re.fullmatch(pattern, clipboard().strip())
        if m:
            set_env(key, m.group(0))
            print(f"[OK] {label} saved.")
            return
        if get_env(key) and input(f"[..] No {label} in the clipboard. Keep the one already saved? (y/n) ").lower().startswith("y"):
            return
        print(f"[!!] The clipboard does not hold a {label}. Copy it again and press Enter.")


print("SUNNY ALERTS - KITE SETUP")
grab("API key", "KITE_API_KEY", r"[a-z0-9]{10,20}")
grab("API secret", "KITE_API_SECRET", r"[a-z0-9]{24,40}")
set_env("PUBLIC_URL", "http://127.0.0.1:8080")
print("\nKite part is DONE.")
input("\nPress Enter to close...")
