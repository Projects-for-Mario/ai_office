@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Установка агента юмор-канала ===
where python >nul 2>nul || (echo Python не найден. Установи Python с python.org с галочкой "Add Python to PATH". & pause & exit /b 1)
where ffmpeg >nul 2>nul || (echo Ставлю ffmpeg... & winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements & echo Закрой окно и запусти install.bat ещё раз. & pause & exit /b 0)
if not exist venv python -m venv venv
call venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || (echo Ошибка установки библиотек & pause & exit /b 1)
echo.
echo Готово. Заполни settings.txt (ключ YouTube, Instagram, Telegram), затем запускай start.bat
pause
