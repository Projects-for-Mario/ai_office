@echo off
chcp 65001 >nul
echo Устанавливаю скилл find-skills (vercel-labs/skills) в Claude Code...
set "DST=%USERPROFILE%\.claude\skills\find-skills"
if not exist "%DST%" mkdir "%DST%"
copy /Y "%~dp0find-skills\SKILL.md" "%DST%\SKILL.md" >nul
copy /Y "%~dp0find-skills\LICENSE.txt" "%DST%\LICENSE.txt" >nul
if exist "%DST%\SKILL.md" (
  echo.
  echo ГОТОВО: %DST%\SKILL.md
) else (
  echo.
  echo ОШИБКА: не удалось скопировать файл.
)
echo.
echo Проверка Node.js ^(скиллу нужна версия 22.20 или новее для команды npx skills^):
node -v 2>nul || echo Node.js не найден - поиск через npx skills работать не будет.
echo.
pause
