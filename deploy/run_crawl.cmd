@echo off
rem Обход из Планировщика Windows (задача skidki-crawl): по умолчанию
rem домашние магазины mechta и alser.
setlocal
cd /d "%~dp0.."
if not exist logs mkdir logs
set PYTHONIOENCODING=utf-8
where uv >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    set "PY=uv run python"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
) else (
    set "PY=py -3"
)
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "TODAY=%%d"
set "LOG=logs\crawl-%TODAY%.log"
set "SHOP_ARGS="
set "PUB_RC=0"
if not "%~1"=="" call :shops %*
echo ===== %DATE% %TIME% start shops=%* >> "%LOG%"
%PY% -m skidki.cli crawl %SHOP_ARGS% >> "%LOG%" 2>&1
set "CRAWL_RC=%ERRORLEVEL%"
echo ===== %DATE% %TIME% exit %CRAWL_RC% >> "%LOG%"
rem Обход удался — публикуем срез. Код возврата публикации важен: раньше
rem падение publish-local маскировалось под успех (LastTaskResult = 0), хотя
rem сайт оставался без свежих данных. Без блока в скобках: внутри него
rem %ERRORLEVEL% раскрывается при разборе строки, то есть до вызова.
if not %CRAWL_RC% EQU 0 goto :after_publish
%PY% -m skidki.cli publish-local >> "%LOG%" 2>&1
set "PUB_RC=%ERRORLEVEL%"
echo ===== %DATE% %TIME% publish-local exit %PUB_RC% >> "%LOG%"
:after_publish
rem Облачный trigger best-effort и независимо от локальных mechta/alser:
rem его ошибка не должна менять CRAWL_RC/PUB_RC и статус задачи.
%PY% -m skidki.cli trigger-cloud >> "%LOG%" 2>&1
echo ===== %DATE% %TIME% trigger-cloud exit %ERRORLEVEL% best effort >> "%LOG%"
forfiles /p logs /m crawl-*.log /d -14 /c "cmd /c del @path" >nul 2>&1
if not %CRAWL_RC% EQU 0 exit /b %CRAWL_RC%
if not %PUB_RC% EQU 0 exit /b %PUB_RC%
exit /b 0

:shops
if "%~1"=="" goto :eof
set "SHOP_ARGS=%SHOP_ARGS% --shop %~1"
shift
goto :shops
