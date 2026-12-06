@echo off
chcp 65001 >nul
echo Отключаю 283 агента agency-agents в Claude Code (их описания тратят токены в каждом запросе).
echo Файлы не удаляются - переносятся в папку agents_off, вернуть можно файлом agents_on.bat.
set "SRC=%USERPROFILE%\.claude\agents"
set "DST=%USERPROFILE%\.claude\agents_off"
if not exist "%SRC%" (echo Папка агентов не найдена - уже отключены. & pause & exit /b)
if not exist "%DST%" mkdir "%DST%"
robocopy "%SRC%" "%DST%" /E /MOVE /NFL /NDL /NJH /NJS >nul
if not exist "%SRC%" mkdir "%SRC%"
echo.
echo ГОТОВО. Агенты лежат в %DST%
pause
