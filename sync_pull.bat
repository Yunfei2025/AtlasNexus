@echo off
REM Windows version of sync_pull.sh: pull bin-v4.0\ and ..\input\ from their remotes.
REM The remote always wins: local files are overwritten, so conflicts cannot occur.
REM
REM Before overwriting, any uncommitted local work (including untracked files) is saved to a git stash,
REM so nothing is lost for good:   git stash list   /   git stash show -p stash@{0}
REM Unpushed local commits are dropped from the branch but stay in `git reflog`.
REM
REM Usage:  sync_pull.bat                         (both repos)
REM         set INPUT_DIR=D:\path\to\input ^&^& sync_pull.bat
setlocal EnableExtensions
set "CODE_DIR=%~dp0."
if not defined INPUT_DIR set "INPUT_DIR=%~dp0..\input"

call :sync_repo "%CODE_DIR%" || goto :fail
call :sync_repo "%INPUT_DIR%" || goto :fail
echo Done.
exit /b 0

:fail
echo sync_pull FAILED.
exit /b 1

:sync_repo
pushd "%~1" || (echo [%~1] directory not found 1>&2 & exit /b 1)
for %%I in ("%CD%") do set "NAME=%%~nxI"
if not exist ".git" (
    echo [%NAME%] not a git repo: %CD% 1>&2
    popd & exit /b 1
)
for /f "delims=" %%x in ('git rev-parse --abbrev-ref HEAD') do set "BRANCH=%%x"
echo [%NAME%] fetching origin (%BRANCH%)...
git fetch origin || (popd & exit /b 1)

set "DIRTY="
for /f "delims=" %%x in ('git status --porcelain') do set "DIRTY=1"
if defined DIRTY (
    git stash push --include-untracked -m "sync_pull backup %date% %time%" >nul || (popd & exit /b 1)
    echo [%NAME%] local changes saved to stash: "sync_pull backup %date% %time%"
)

git reset --hard "origin/%BRANCH%" || (popd & exit /b 1)
for /f "delims=" %%x in ('git log -1 --format^="%%h: %%s"') do echo [%NAME%] now at %%x
popd
exit /b 0
