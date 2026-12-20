"""Saves the ngrok authtoken from the clipboard into ngrok's own config (never shown)."""
import re, subprocess, sys
NGROK = sys.argv[1]

def clipboard():
    return subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                          capture_output=True, text=True).stdout.strip()

while True:
    input("SUNNY ALERTS - NGROK SETUP\n\nPress the Copy button next to 'Your Authtoken', then PRESS ENTER here... ")
    m = re.search(r"\b[0-9A-Za-z]{20,}_[0-9A-Za-z]{15,}\b", clipboard())
    if m:
        break
    print("\n[!!] No ngrok token found on the clipboard. Press Copy again, then Enter.\n")
r = subprocess.run([NGROK, "config", "add-authtoken", m.group(0)], capture_output=True, text=True)
subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ' '"])
print("\nOK - token saved. You can close this window." if r.returncode == 0 else "\n[!!] ngrok did not accept it: " + r.stderr[-200:])
input("\nPress Enter to close.")
