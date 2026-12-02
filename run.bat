@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Создаю виртуальное окружение...
    py -3.13 -m venv .venv || goto :error
    echo [2/2] Ставлю зависимости...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :error
)

if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo.
    echo Вставь токен бота в файл .env и запусти заново.
    notepad ".env"
    pause
    exit /b 0
)

".venv\Scripts\python.exe" bot.py
pause
exit /b 0

:error
echo.
echo Не получилось установить зависимости. Проверь, что установлен Python 3.13.
pause
exit /b 1
