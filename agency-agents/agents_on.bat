@echo off
chcp 65001 >nul
set "SRC=%USERPROFILE%\.claude\agents_off"
set "DST=%USERPROFILE%\.claude\agents"
if not exist "%SRC%" (echo Папка agents_off не найдена. & pause & exit /b)
robocopy "%SRC%" "%DST%" /E /MOVE /NFL /NDL /NJH /NJS >nul
echo ГОТОВО. Агенты снова включены.
pause
