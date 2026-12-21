@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "MINUTE_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined MINUTE_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "MINUTE_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venvs\numeric_excel\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venvs\numeric_excel\Scripts\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venv\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined MINUTE_PYTHON for %%P in (python.exe) do set "MINUTE_PYTHON=%%~$PATH:P"
if not defined MINUTE_PYTHON goto failed
"%MINUTE_PYTHON%" -B -X utf8 -m minute_etf_basis.ufx_check
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo UFX offline diagnostics require the company Python 3.10+ environment with Tk.
echo Please provide the Python version and error type only. Do not send paths or credentials.
pause
popd
exit /b 1
