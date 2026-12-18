@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "MINUTE_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined MINUTE_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "MINUTE_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venvs\numeric_excel\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venvs\numeric_excel\Scripts\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venv\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined MINUTE_PYTHON for %%P in (python.exe) do set "MINUTE_PYTHON=%%~$PATH:P"
if not defined MINUTE_PYTHON goto failed
chcp 65001 >nul
"%MINUTE_PYTHON%" -B -s -X utf8 -m minute_etf_basis.company_check
set "RESULT=%ERRORLEVEL%"
if exist "local_artifacts\minute_etf_basis\company_checks" explorer.exe "%CD%\local_artifacts\minute_etf_basis\company_checks"
popd
pause
exit /b %RESULT%
:failed
echo Set SWHY_DELTA1_PYTHON to a valid project Python environment.
popd
pause
exit /b 1
