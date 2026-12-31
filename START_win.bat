@echo off
REM AtlasNexus Daily Console Launcher
REM This script activates the conda environment and starts the Dash app

echo ============================================================
echo AtlasNexus Daily Console Launcher
echo ============================================================
echo.

REM Activate standalone 'prod' env (no conda.bat needed)
echo [1/3] Activating standalone env 'prod'...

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

REM -- 2. Dash server (separate window, auto-closes on exit) ------
echo [2/3] Starting Dash server on port 8080...
set FI_SHOW_LOG_WINDOW=0
REM Runtime toggles: keep initialization/EOD off; intraday Wind refresh defaults on.
REM Wind is enabled by default; set FI_DISABLE_WIND=1 only when troubleshooting.
set FI_AUTO_INITIALISE=0
if not defined FI_AUTO_REFRESH set FI_AUTO_REFRESH=1
set FI_AUTO_EOD=0
cd /d "%~dp0"
start "AtlasNexus Server" cmd /k "call run_daily_server.bat"
echo       Started in background window.
if exist "%~dp0..\input\accounts\offshore.json" (
    start "AtlasNexus Offshore" cmd /k "call run_daily_server.bat offshore"
    echo       Offshore account starting on port 8082.
)
echo.

REM Give the server a moment to bind the port
timeout /t 4 /nobreak >nul

REM -- 3. Cloudflare tunnel (this window) ------------------------
echo [3/3] Starting Cloudflare tunnel (anwin ^> anwin.mayunfei.org)...
echo.
echo   Local:   http://127.0.0.1:8080
echo   Public:  https://anwin.mayunfei.org
echo   iPhone:  https://anwin.mayunfei.org/m
echo.
echo Share https://anwin.mayunfei.org with your friends.
echo Close this window to stop the tunnel (server window closes separately).
echo ============================================================
echo.

REM Use the config created by `cloudflared tunnel create`/the login setup.
REM Older machines may still have the dedicated anwin.yml file.
set "CF_CONFIG=%USERPROFILE%\.cloudflared\anwin.yml"
if not exist "%CF_CONFIG%" set "CF_CONFIG=%USERPROFILE%\.cloudflared\config.yml"

where cloudflared >nul 2>&1
if errorlevel 1 (
    echo ERROR: cloudflared.exe was not found on PATH.
    echo        Install it, then reopen this window and try again.
    pause
    exit /b 1
)

if not exist "%CF_CONFIG%" (
    echo ERROR: No Cloudflare tunnel config was found.
    echo        Expected: %USERPROFILE%\.cloudflared\config.yml
    echo        Run: cloudflared tunnel login
    pause
    exit /b 1
)

echo       Using tunnel config: %CF_CONFIG%
cloudflared tunnel --config "%CF_CONFIG%" run anwin

if errorlevel 1 (
    echo.
    echo ERROR: Cloudflare tunnel failed to start.
    echo        Check the tunnel credentials and hostname in:
    echo        %CF_CONFIG%
)
pause
