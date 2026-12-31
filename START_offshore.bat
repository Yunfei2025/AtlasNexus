@echo off
REM Offshore account on its own (Windows). START_win.bat starts both accounts instead.
if not defined PROD_ENV if exist "D:\cmbc\.conda\envs\prod\python.exe" set "PROD_ENV=D:\cmbc\.conda\envs\prod"
if not defined PROD_ENV set "PROD_ENV=%USERPROFILE%\.conda\envs\prod"

if not exist "%PROD_ENV%\python.exe" (
    echo ERROR: Could not find python.exe under %PROD_ENV%.
    echo Set PROD_ENV to the full path of your prod environment and try again.
    pause
    exit /b 1
)

set "PATH=%PROD_ENV%;%PROD_ENV%\Scripts;%PROD_ENV%\Library\bin;%PATH%"
set CONDA_PREFIX=%PROD_ENV%
set CONDA_DEFAULT_ENV=prod

echo       OK
echo.

set FI_SHOW_LOG_WINDOW=0
set FI_OPEN_BROWSER=1
cd /d "%~dp0"
echo Offshore server: http://127.0.0.1:8082   (close this window to stop it)
call run_daily_server.bat offshore
