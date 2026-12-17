@echo off
setlocal
pushd "%~dp0.." || exit /b 1
set "MINUTE_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined MINUTE_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "MINUTE_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venvs\numeric_excel\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venvs\numeric_excel\Scripts\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venv\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined MINUTE_PYTHON set "MINUTE_PYTHON=python.exe"
"%MINUTE_PYTHON%" -m pip install "codebuddy-agent-sdk==0.3.307"
set "code=%errorlevel%"
popd
pause
exit /b %code%
