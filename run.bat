@echo off
setlocal
cd /d "%~dp0"

rem Без аргументів — запуск у вікні без консоли (якщо є venv).
if not "%~1"=="" goto console
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m sound2mp3
  exit /b 0
)

:console
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m sound2mp3 %*
  exit /b %errorlevel%
)
python -m sound2mp3 %*
