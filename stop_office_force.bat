@echo off
chcp 65001 >nul
rem Принудительно закрывает зависший ИИ-офис и его агентов (только их — по папкам ai_office, rehab_reels_agent, comedy_agent).
echo Закрываю ИИ-офис и агентов...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'ai_office|rehab_reels_agent|comedy_agent' -and $_.Name -notmatch 'cmd.exe|powershell' };" ^
  "$p | ForEach-Object { Write-Host ('  закрываю ' + $_.Name + ' (' + $_.ProcessId + ')'); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };" ^
  "if (-not $p) { Write-Host '  ничего не запущено' }"
echo.
echo Готово. Теперь запусти start_office.bat
pause
