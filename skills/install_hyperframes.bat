@echo off
chcp 65001 >nul
echo Установка HyperFrames (анимация и графика из HTML) для Claude Code.
echo.
where node >nul 2>nul
if errorlevel 1 (
  echo ОШИБКА: Node.js не найден. Установите Node.js 22 или новее с nodejs.org и запустите этот файл снова.
  pause & exit /b
)
for /f "tokens=1 delims=." %%v in ('node -v') do set NODEMAJOR=%%v
set NODEMAJOR=%NODEMAJOR:v=%
echo Node.js: 
node -v
if %NODEMAJOR% LSS 22 (
  echo.
  echo ОШИБКА: нужен Node.js 22 или новее. Обновите Node.js с nodejs.org и запустите этот файл снова.
  pause & exit /b
)
where ffmpeg >nul 2>nul
if errorlevel 1 echo ВНИМАНИЕ: ffmpeg не найден в PATH - рендер видео работать не будет.
echo.
echo Шаг 1 из 2: ставлю навыки HyperFrames для Claude Code (может занять пару минут)...
call npx --yes hyperframes@latest skills update
echo.
echo Шаг 2 из 2: проверяю, что команда работает...
call npx --yes hyperframes@latest --version
if not exist "F:\ai_office\hyperframes" mkdir "F:\ai_office\hyperframes"
echo.
echo ГОТОВО. Папка для проектов: F:\ai_office\hyperframes
echo Пришлите Claude скриншот этого окна.
pause
