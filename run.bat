@echo off
rem Double-click this file to fetch the news, build the brief and email it.
cd /d "%~dp0"
echo Fetching news and building the brief. This takes a few minutes...
echo (Ollama must be running.)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_daily.ps1"
echo.
echo Finished. Result:
powershell -NoProfile -Command "Select-String -Path ('logs\run-' + (Get-Date -Format yyyy-MM-dd) + '.log') -Pattern 'Email:','Telegram:','No delivery','Traceback','Error:' | Select-Object -Last 3 -ExpandProperty Line"
echo.
echo The brief is in the reports folder; the full log is in the logs folder.
pause
