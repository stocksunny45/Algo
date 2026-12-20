# Restart the alert bot only when no market check is running (a check takes ~90 s after :x0:25 / :x5:25).
# The bot is started by the Windows task "Sunny Alerts", so closing Claude never stops it.
$s = (Get-Date).Minute % 5 * 60 + (Get-Date).Second
if ($s -ge 20 -and $s -lt 150) { Start-Sleep (150 - $s) }
Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'bot\.py' } | % { Stop-Process -Id $_.ProcessId -Force }
Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" | ? { $_.CommandLine -match 'Start Sunny Alerts' } | % { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep 2
Stop-ScheduledTask -TaskName 'Sunny Alerts' -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName 'Sunny Alerts'
