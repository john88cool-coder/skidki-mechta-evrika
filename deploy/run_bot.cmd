@echo off
rem Слушатель Telegram (задача skidki-bot): кнопки и команды групп уведомлений.
setlocal
cd /d "%~dp0.."
if not exist logs mkdir logs
set PYTHONIOENCODING=utf-8
set "PY=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=py -3"
rem Ротацию ведёт сам слушатель (RotatingFileHandler: 2 МБ x 3):
rem дописывать через >> нельзя — logs\bot.log рос без границ.
set "SKIDKI_BOT_LOG=logs\bot.log"
%PY% -m skidki.cli bot --log-file "%SKIDKI_BOT_LOG%"
rem Слушатель не должен завершаться: выход — сбой, Планировщик перезапустит.
exit /b 1
