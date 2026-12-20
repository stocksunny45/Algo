"""Builds "Telegram Bot Setup Guide.pdf" (large font, colourful, landscape)."""
import os
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, KeepTogether, CondPageBreak, Table, TableStyle
from pdfstyle import H, H2, P, table, PAGE, NAVY

HERE = os.path.dirname(os.path.abspath(__file__))
BIG = ParagraphStyle("BIG", parent=P, fontSize=14.5, leading=20)
STEP = ParagraphStyle("STEP", parent=BIG, leftIndent=26, bulletIndent=4, spaceAfter=5)
CODE = ParagraphStyle("CODE", parent=BIG, fontName="Courier-Bold", fontSize=12.5, leading=16.5, textColor=colors.HexColor("#0b3d2e"),
                      backColor=colors.HexColor("#eaf7ef"), borderColor=colors.HexColor("#9fd3b4"), borderWidth=0.8,
                      borderPadding=(6, 8, 6, 8), leftIndent=10, rightIndent=10, spaceBefore=6, spaceAfter=10)
NOTE = ParagraphStyle("NOTE", parent=BIG, backColor=colors.HexColor("#fff6dd"), borderColor=colors.HexColor("#e0b84a"),
                      borderWidth=0.8, borderPadding=(7, 9, 7, 9), spaceBefore=8, spaceAfter=10)
WARN = ParagraphStyle("WARN", parent=NOTE, backColor=colors.HexColor("#fdecea"), borderColor=colors.HexColor("#d9534f"))


def steps(*items, start=1):
    return [Paragraph(t, STEP, bulletText=f"{i}.") for i, t in enumerate(items, start)]


def code(*lines):
    return Paragraph("<br/>".join(l.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace(" ", "&nbsp;")
                                  for l in lines), CODE)


S = []
S += [Paragraph("Trade Alert Bot - Setup Guide", H),
      Paragraph("Your strategy calls on your phone (Telegram), even when your PC is off. The bot runs on a small cloud server, "
                "watches the market every 5 minutes with your Zerodha Kite login, and sends <b>BUY</b>, <b>STOP MOVED</b> and "
                "<b>EXIT</b> alerts. It never places an order by itself.", BIG),
      Paragraph("<b>Start with paper trading.</b> Live results on 7 and 8 Dec 2026 were -Rs 14,660 and -Rs 9,236. Follow the alerts "
                "on paper for a few weeks and compare them with real option prices before using real money.", WARN),
      Paragraph("What it sends", H2),
      table([["Group", "Strategy", "When", "What"],
             ["Index intraday", "Trend Pullback", "10:15 - 13:00", "WATCH level, BUY 1 strike ITM, stop moves, EXIT by 15:15"],
             ["Index intraday", "Trend Rider 15m / Improved Rules 1h", "after a 9/20 EMA cross", "BUY on a break of the alert candle, 1R trail, EXIT 15:15"],
             ["Index BTST", "BTST CE and PE", "15:20", "BUY 4 strikes ITM, SELL next day 09:20"],
             ["Expiry", "Trending Expiry", "12:00 on expiry day", "BUY ITM option, trailing stop, exit by 15:15"],
             ["Expiry", "Hero Zero", "after 14:00", "BUY OTM option on a break of the day's high/low, exit 15:20"],
             ["Expiry", "Gamma Blast", "12:00 - 14:30", "BUY ATM on a 15-min close beyond the morning range, exit 15:15"],
             ["Stock intraday", "Best Stock Selection", "09:20 - 11:00", "BUY 1 strike ITM on a pullback, stop, 1:3 target, 15:15"],
             ["Stock intraday", "Stocks-in-Play", "09:45 - 13:00", "WATCH the day's top stock, BUY on a range break, trail"],
             ["Index swing", "Swing Index Options", "signal 15:30, buy 09:20", "BUY next-month ITM, stop sent each evening, up to 20 days"],
             ["Stock swing", "Momentum Burst Swing", "15:15", "BUY 1 strike ITM, stop + 3R target, up to 7 days (v2 lots shown)"]],
            [30 * mm, 42 * mm, 38 * mm, 70 * mm], font=7.8, right_from=9),
      Paragraph("Every alert is its own message, and its first line names the group and the strategy (for example "
                "<b>INDEX OPTIONS SWING | Swing Index Options</b>). Each group can also go to its own Telegram group (Step 7). "
                "1 lot (NIFTY 65, SENSEX 20). No gap strategies, no stock futures, no option selling.", BIG),
      CondPageBreak(75 * mm), Paragraph("What it costs", H2),
      table([["Item", "Cost"], ["Telegram bot", "Free"], ["Kite Connect app (developers.kite.trade)", "about Rs 500 a month"],
             ["Cloud server: Oracle Cloud free tier", "Free (card needed for sign-up)"],
             ["or a small VPS (1 GB RAM, Ubuntu)", "about Rs 300 - 600 a month"]], [110 * mm, 70 * mm], font=9.6, right_from=9),
      CondPageBreak(120 * mm)]

S += [Paragraph("Your setup now - bot on your PC, login from your phone", H2),
      Paragraph("Done on 10 Dec 2026: the Telegram bot <b>Sunny Alerts</b> (@sunny_trade_alerts_bot) is connected to your phone, "
                "the keys are saved on the PC, and Kite uses your existing app <b>MyDataDownloader</b> (Redirect URL "
                "<font face='Courier'>http://127.0.0.1:8080/kite/callback</font>). Steps 1 - 8 below are only for moving the bot "
                "to a cloud server later.", BIG),
      Paragraph("Every trading day:", BIG),
      *steps("<b>PC, before 09:00:</b> switch on the PC and double-click <b>Start Sunny Alerts</b> on the Desktop. A black "
             "window opens - keep it open (minimise it). The PC must stay on, with internet, until 15:40.",
             "<b>Phone, 09:00:</b> the bot sends <b>Good morning</b>. Tap <b>Log in to Kite</b> and log in (password + TOTP).",
             "The page then says <b>\"This site can't be reached\"</b> - that is normal.",
             "Copy that page's address: in Telegram's browser tap the <b>... menu - Copy link</b>; in Chrome tap the address bar "
             "and <b>Copy</b>.",
             "Paste it in the <b>Sunny Alerts</b> chat and send. The bot deletes it, then says <b>Kite login OK</b> and, about 3 "
             "minutes later, <b>Ready</b>.",
             "The login link works once, for a few minutes. Late or failed? Send <b>/login</b> and do it again. At the PC you can "
             "instead log in in Chrome there - it finishes by itself."),
      Paragraph("<b>Kite app:</b> MyDataDownloader is paid until <b>02 Jan 2027</b>. Before that, press <b>Extend</b> on "
                "developers.kite.trade (about Rs 500 a month), or the bot gets no prices. That is also the time to decide about "
                "the cloud server.", WARN),
      CondPageBreak(120 * mm)]

S += [Paragraph("Step 1 - Check the messages on your PC first (replay mode)", H2),
      Paragraph("Replay runs the same code on past days (7 - 10 Dec 2026) from your saved data and prints every message. "
                "No keys needed.", BIG),
      *steps("Open PowerShell in the <b>Telegram Bot</b> folder.",
             "Run the commands below. The output is also saved in <b>replay_output.txt</b>, and sample day PDFs are in "
             "<b>Sample Reports</b>."),
      code("pip install -r requirements.txt", "python replay.py 2026-12-07 2026-12-08 2026-12-09 2026-12-10",
           "python replay.py 2026-12-07 --pdf"),
      Paragraph("Option prices in replay are <b>estimates</b> (Kite has no prices for expired options). The live bot shows the real "
                "price from Kite at the moment of each alert.", NOTE),
      CondPageBreak(80 * mm), Paragraph("Step 2 - Create your Telegram bot (5 minutes)", H2),
      *steps("In Telegram, search <b>@BotFather</b> (blue tick) and tap <b>Start</b>.",
             "Send <b>/newbot</b>. Give a name (e.g. <i>Sunny Alerts</i>) and a username ending in <b>bot</b> "
             "(e.g. <i>sunny_alerts_2026_bot</i>).",
             "BotFather replies with a <b>token</b> like <font face='Courier'>123456789:ABC...</font>. This is TELEGRAM_BOT_TOKEN. "
             "Keep it secret.",
             "Open your new bot and send it <b>hi</b> (needed later to find your chat id)."),
      CondPageBreak(120 * mm)]

S += [Paragraph("Step 3 - Get a cloud server", H2),
      Paragraph("<b>Option A - Oracle Cloud free tier (free):</b>", BIG),
      *steps("Go to <b>oracle.com/cloud/free</b>, sign up (choose the <b>Mumbai</b> or <b>Hyderabad</b> home region).",
             "Menu - Compute - Instances - <b>Create instance</b>. Image: <b>Ubuntu 22.04</b>. Shape: <b>Ampere VM.Standard.A1.Flex</b>, "
             "1 OCPU, 6 GB (always free). Save the SSH private key it offers.",
             "After it starts, copy the <b>Public IP address</b> (e.g. 123.45.67.89).",
             "Open port 8080 (for the Kite login page): Instance - Subnet - Security List - <b>Add Ingress Rule</b>: "
             "source 0.0.0.0/0, TCP, destination port <b>8080</b>."),
      Paragraph("<b>Option B - a small VPS</b> (Hostinger, DigitalOcean, AWS Lightsail ... Rs 300-600 a month): pick <b>Ubuntu 22.04</b>, "
                "1 GB RAM, a Mumbai/Bangalore region. Note the public IP and allow TCP port 8080 in its firewall.", BIG),
      CondPageBreak(70 * mm), Paragraph("Step 4 - Create the Kite Connect app", H2),
      *steps("Go to <b>developers.kite.trade</b>, log in, add credits, and <b>Create new app</b> (type <b>Connect</b>, the paid one "
             "with market data and historical candles - about Rs 500 a month).",
             "Zerodha Client ID: your own. <b>Redirect URL</b>: <font face='Courier'>http://YOUR-SERVER-IP:8080/kite/callback</font>",
             "Save. Copy the <b>API key</b> and <b>API secret</b> - these are KITE_API_KEY and KITE_API_SECRET."),
      CondPageBreak(120 * mm)]

S += [Paragraph("Step 5 - Copy the bot to the server", H2),
      *steps("Install <b>WinSCP</b> on your PC (free). New session: SFTP, host = server IP, user = <b>ubuntu</b>, "
             "Advanced - SSH - Authentication - your private key file.",
             "Create the folder <b>/home/ubuntu/alertbot</b> and copy these files into it from the Telegram Bot folder: "
             "all <b>.py</b> files, <b>universe.json</b>, <b>requirements.txt</b>, <b>.env.example</b>, <b>alertbot.service</b>."),
      Paragraph("Step 6 - Install (copy-paste in the server terminal)", H2),
      Paragraph("Open a terminal to the server (WinSCP - Commands - Open in PuTTY, or <b>ssh ubuntu@YOUR-SERVER-IP</b>), then:", BIG),
      code("sudo apt update && sudo apt install -y python3-venv",
           "cd ~/alertbot && python3 -m venv venv",
           "venv/bin/pip install -r requirements.txt",
           "sudo timedatectl set-timezone Asia/Kolkata"),
      Paragraph("Oracle only - also open port 8080 inside Ubuntu:", BIG),
      code("sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 8080 -j ACCEPT",
           "sudo netfilter-persistent save"),
      CondPageBreak(120 * mm)]

S += [Paragraph("Step 7 - Fill in your keys (.env file)", H2),
      Paragraph("You type your secrets only on your own server. Never send them in chat or put them in any other file.", WARN),
      code("cd ~/alertbot && cp .env.example .env && nano .env"),
      *steps("Fill <b>TELEGRAM_BOT_TOKEN</b>, <b>KITE_API_KEY</b>, <b>KITE_API_SECRET</b>, and "
             "<b>PUBLIC_URL=http://YOUR-SERVER-IP:8080</b>. Save: Ctrl+O, Enter, Ctrl+X.",
             "Find your chat id (you sent <b>hi</b> to the bot in Step 2):"),
      code("venv/bin/python get_chat_id.py"),
      *steps("Copy the line <b>TELEGRAM_CHAT_ID=...</b> into .env (nano .env again). The bot answers only this chat.",
             "Keep <b>ORDER_BUTTON=false</b> while paper trading. All strategies are on; set any of them to <b>false</b> to "
             "stop its calls.",
             "<b>Separate chats (optional):</b> make a Telegram group per strategy group (e.g. <i>Index Swing calls</i>), add your "
             "bot, send <b>hi</b> in it, run get_chat_id.py again and paste the group id (starts with -) into "
             "<b>TELEGRAM_CHAT_INDEX_SWING=</b> and so on. Empty lines = everything comes to your own chat.",
             "Add market holidays in <b>HOLIDAYS=</b> (comma separated dates).", start=3),
      Paragraph("Step 8 - Start the bot (runs 24x7, restarts by itself)", H2),
      code("sudo cp alertbot.service /etc/systemd/system/",
           "sudo systemctl daemon-reload && sudo systemctl enable --now alertbot",
           "systemctl status alertbot"),
      Paragraph("You get <b>\"Alert bot started\"</b> in Telegram. Logs: <font face='Courier'>journalctl -u alertbot -f</font>. "
                "After changing .env: <font face='Courier'>sudo systemctl restart alertbot</font>", BIG),
      CondPageBreak(120 * mm)]

S += [Paragraph("Every trading day on the cloud server (1 minute, from your phone)", H2),
      *steps("<b>09:00</b> the bot sends <b>Good morning</b> with a <b>Log in to Kite</b> button.",
             "Tap it, log in on the Zerodha page (user id, password, the TOTP/app code).",
             "The page says <b>Logged in to Kite</b>, and Telegram says <b>Kite login OK</b> then <b>Ready</b>. Done - alerts come "
             "automatically until 15:35.",
             "Missed the 09:00 message? Send <b>/login</b> any time."),
      Paragraph("Zerodha ends every login at about 6 AM the next day, so this tap is needed every morning. The BTST 09:20 exit, "
                "the swing BUY at 09:20 and swing stop alerts also need that day's login - log in before 09:20. With stock "
                "options on, getting ready takes about 3 minutes after login.", NOTE),
      Paragraph("<b>Swing trades:</b> the bot remembers open swing positions across days. Swing Index Options sends its signal "
                "after 15:30 and the BUY at 09:20 next day; every evening it sends the new stop. Momentum Burst sends BUY at about "
                "15:15 (buy before the close) and EXIT when the stop, target or day-7 close comes. /status lists open swing "
                "positions.", NOTE),
      Paragraph("Commands", H2),
      table([["Command", "What it does"], ["/status", "Login state, paused or not, last scan, open BTST and swing positions"],
             ["/today", "Today's BUY and EXIT alerts with prices"], ["/pause  /resume", "Stop / restart alerts"],
             ["/report", "Today's PDF (same colourful style as your daily trade checks)"], ["/login", "A fresh Kite login link"]],
            [50 * mm, 130 * mm], font=9.6, right_from=9),
      CondPageBreak(80 * mm), Paragraph("Reading an alert", H2),
      table([["Alert", "Meaning"], ["WATCH", "A setup formed. Nothing to do yet; BUY follows only if the level breaks in time"],
             ["BUY", "Buy 1 lot of the option shown. The line 'Option: BUY at about Rs X | SL Rs Y | Target Rs Z' gives the "
                     "option prices (from the live price; SL / target = the option's value at the index / stock stop and target)"],
             ["STOP MOVED", "Trail: move your stop to the new level; 'Option SL now about Rs ...' is the same stop as an option price"],
             ["EXIT / SELL", "Sell the option now (stop, trail, target or time exit)"],
             ["Day over (15:40)", "One summary message per strategy, in that strategy's chat"],
             ["CANCELLED / info", "Setup expired or a rule said no trade today"]],
            [50 * mm, 130 * mm], font=9.6, right_from=9),
      CondPageBreak(120 * mm)]

S += [Paragraph("Optional - the Place order button", H2),
      Paragraph("Off by default. If you set <b>ORDER_BUTTON=true</b>, BUY and EXIT alerts get a <b>Place order</b> button. Tapping it "
                "shows a confirm message (contract, quantity, price); the order is sent to Zerodha only when you tap <b>Yes</b>. "
                "It is a LIMIT order about 2% beyond the price at that moment, product NRML. Buttons stop working 20 minutes after "
                "the alert. Use it only after paper trading looks right.", BIG),
      Paragraph("Problems?", H2),
      table([["You see", "Do this"],
             ["No 09:00 message", "systemctl status alertbot; check the server is running and the date is not in HOLIDAYS"],
             ["Phone shows \"can't be reached\" after login", "Normal while the bot runs on the PC: copy the page address and send it to the bot"],
             ["No reply after sending the address", "The PC is off or the black window was closed: start Start Sunny Alerts, then /login"],
             ["Login page does not open", "Port 8080 not open (Step 3 / Step 6), or the Redirect URL in the Kite app is wrong"],
             ["\"This login link is old\"", "Send /login and use the newest link"],
             ["\"Not logged in to Kite today\"", "Send /login"],
             ["\"Kite session expired\"", "Send /login (happens if you log in to Kite Connect elsewhere)"],
             ["Late alert note", "The bot was restarted or Kite was slow; check the price before acting"]],
            [52 * mm, 128 * mm], font=8.6, right_from=9),
      Paragraph("Updating the bot later: copy the new .py files with WinSCP, then <font face='Courier'>sudo systemctl restart "
                "alertbot</font>. Your .env and the state folder stay as they are.", BIG)]


def footer(cv, doc):
    cv.saveState(); cv.setFont("Helvetica", 9); cv.setFillColor(colors.HexColor("#52514e"))
    cv.drawString(15 * mm, 9 * mm, "Trade Alert Bot - Setup Guide. Alerts only, paper-trade first. Not investment advice.")
    cv.drawRightString(PAGE[0] - 15 * mm, 9 * mm, f"Page {doc.page}"); cv.restoreState()


out = os.path.join(HERE, "Telegram Bot Setup Guide.pdf")
SimpleDocTemplate(out, pagesize=PAGE, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=16 * mm,
                  title="Trade Alert Bot - Setup Guide").build(S, onFirstPage=footer, onLaterPages=footer)
print("written:", out)
