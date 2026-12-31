@echo off
setlocal
set "PYTHONOPTIMIZE="
if not defined MCVLN_PYTHON set "MCVLN_PYTHON=python"
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
"%MCVLN_PYTHON%" -B -X utf8 -m benchmark200 run %*
exit /b %ERRORLEVEL%
