@echo off
chcp 65001 >nul
cd /d "%~dp0"
call venv\Scripts\activate.bat
echo Юмор-канал. Команды:
echo   python comedy.py --login     - первый вход в новый Instagram
echo   python comedy.py --find      - найти ролики на YouTube и показать список
echo   python comedy.py --preview   - смонтировать 2 ролика без публикации (data\prepared)
echo   python comedy.py             - основной режим
echo   python comedy.py --status    - что сделано
echo   python comedy.py --analyze   - анализ: что заходит (data\analytics.csv)
echo   python comedy.py --ideas     - идеи для съёмки: тренды + что заходит (data\ideas.txt)
echo   python comedy.py --compilation - собрать подборку Топ-5 сейчас (выйдет вечером)
echo   python comedy.py --remake    - удалить готовые ролики и смонтировать заново
echo   python comedy.py --recaption - переписать подписи у готовых роликов (без перемонтажа)
echo.
cmd /k
