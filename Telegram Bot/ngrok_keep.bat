@echo off
title NGROK - phone login link (keep open)
:loop
"C:\Users\PC\AppData\Local\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe" http --config "D:\Second Cluade\Sunny's Trading Research\Telegram Bot\ngrok.yml" --url=purging-banana-surname.ngrok-free.dev 8080 --log=stdout > ngrok.log 2>&1
echo ngrok stopped - retrying in 15 seconds...
timeout /t 15 /nobreak >nul
goto loop
