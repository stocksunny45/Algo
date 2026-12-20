"""Small window to save the ElevenLabs API key as a Windows user environment variable (the key is never printed or logged)."""
import tkinter as tk, winreg, ctypes

def save():
    k = box.get().strip()
    if not k.startswith("sk_") or any(c in k for c in ":/?&= "):
        msg.config(text="That is not the API key (it should start with sk_). Copy the key itself, not the page link.", fg="#ff4d5e"); return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as h:
        winreg.SetValueEx(h, "ELEVENLABS_API_KEY", 0, winreg.REG_SZ, k)
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 2000, None)   # tell Windows it changed
    box.delete(0, "end")
    msg.config(text="Saved. You can close this window and tell Claude \"key saved\".", fg="#2ee59d")

root = tk.Tk(); root.title("Momemtum Hunt - save ElevenLabs key"); root.configure(bg="#111114"); root.attributes("-topmost", True)
tk.Label(root, text="Paste your ElevenLabs API key (Ctrl+V), then click Save", bg="#111114", fg="#f4f4f5",
         font=("Segoe UI", 12, "bold")).pack(padx=24, pady=(22, 10))
box = tk.Entry(root, show="*", width=52, font=("Consolas", 12)); box.pack(padx=24); box.focus()
tk.Button(root, text="Save", command=save, bg="#ff5b1f", fg="white", font=("Segoe UI", 12, "bold"), relief="flat",
          padx=26, pady=6).pack(pady=14)
msg = tk.Label(root, text="", bg="#111114", fg="#9a9aa3", font=("Segoe UI", 11)); msg.pack(padx=24, pady=(0, 20))
root.bind("<Return>", lambda e: save())
root.mainloop()
