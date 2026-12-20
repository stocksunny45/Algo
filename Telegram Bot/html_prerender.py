"""Pre-draws a page with headless Chrome/Edge so the saved HTML shows its numbers and tables even in viewers
that do not run JavaScript (iPad Files / Telegram / mail previews). With JavaScript the page still works."""
import os, shutil, tempfile, subprocess

BROWSERS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]


def prerender(html):
    exe = next((b for b in BROWSERS if os.path.exists(b)), None)
    if not exe:
        print("prerender: no Chrome/Edge found - file keeps working, but only where JavaScript runs")
        return html
    tmp = tempfile.mkdtemp(prefix="prerender_")
    try:
        page = os.path.join(tmp, "page.html")
        open(page, "w", encoding="utf-8").write(html)
        out = subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                              f"--user-data-dir={os.path.join(tmp, 'profile')}", "--virtual-time-budget=5000",
                              "--window-size=1280,900", "--dump-dom", "file:///" + page.replace("\\", "/")],
                             capture_output=True, timeout=90)
        dom = out.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
        if dom[:15].lower() == "<!doctype html>":
            dom = dom[15:].lstrip()
        if not dom.startswith("<html") or len(dom) < len(html) // 2:
            print("prerender: browser gave no page - keeping the JavaScript-only version")
            return html
        return "<!DOCTYPE html>\n" + dom
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
