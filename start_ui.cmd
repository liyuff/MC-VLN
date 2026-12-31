@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if defined MCVLN_PYTHON goto run
if exist ".venv\Scripts\python.exe" set "MCVLN_PYTHON=%CD%\.venv\Scripts\python.exe"
if defined MCVLN_PYTHON goto run
if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" set "MCVLN_PYTHON=%VIRTUAL_ENV%\Scripts\python.exe"
if defined MCVLN_PYTHON goto run
if exist ".cache\studio\runtime\python.exe" set "MCVLN_PYTHON=%CD%\.cache\studio\runtime\python.exe"
if defined MCVLN_PYTHON goto run
if exist "%~d0\Codex\MC-VLN-Studio\runtime\python.exe" set "MCVLN_PYTHON=%~d0\Codex\MC-VLN-Studio\runtime\python.exe"
if not defined MCVLN_PYTHON set "MCVLN_PYTHON=python"
:run
if "%~1"=="" (
    if not defined MCVLN_REPLAY_ARCHIVE if exist ".cache\studio\history.txt" set /p "MCVLN_REPLAY_ARCHIVE=" < ".cache\studio\history.txt"
    "%MCVLN_PYTHON%" -B -m dev_ui --open-browser
) else (
    "%MCVLN_PYTHON%" -B -m dev_ui %*
)
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" pause
exit /b %result%
