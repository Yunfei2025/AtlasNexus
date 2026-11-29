@echo off
REM Windows version of push_all.sh. One-shot publish: commit + push input\ (squashing old history via
REM input\snapshot.bat) and bin-v4.0 (code).
REM Usage: push_all.bat [-m "message"]   (message applies to bin-v4.0)
setlocal EnableExtensions
set "HERE=%~dp0"
set "MSG=update"
if "%~1"=="-m" set "MSG=%~2"

echo == input/ (data snapshot) ==
call "%HERE%..\input\snapshot.bat" || (echo input snapshot FAILED & exit /b 1)

echo == bin-v4.0 (code) ==
cd /d "%HERE%"
git add -A || exit /b 1
git diff --cached --quiet
if errorlevel 1 (git commit -q -m "%MSG%" || exit /b 1)
for /f "delims=" %%x in ('git rev-parse --abbrev-ref HEAD') do set "BRANCH=%%x"
git push -q origin "%BRANCH%" || exit /b 1
for /f "delims=" %%x in ('git status -sb') do (echo %%x & goto :done)
:done
echo done
