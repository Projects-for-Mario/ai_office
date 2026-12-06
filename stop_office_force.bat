@echo off
chcp 65001 >nul
rem Принудительно закрывает зависший ИИ-офис и его агентов (только процессы из папки программы).
echo Закрываю ИИ-офис и агентов...
set "AIO_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine.IndexOf($env:AIO_DIR.TrimEnd('\\'), [StringComparison]::OrdinalIgnoreCase) -ge 0 -and $_.Name -notmatch 'cmd.exe|powershell' };" ^
  "$p | ForEach-Object { Write-Host ('  закрываю ' + $_.Name + ' (' + $_.ProcessId + ')'); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };" ^
  "if (-not $p) { Write-Host '  ничего не запущено' }"
echo.
echo Готово. Теперь запусти start_office.bat
pause
