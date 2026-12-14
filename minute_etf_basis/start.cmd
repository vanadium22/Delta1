@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "MINUTE_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined MINUTE_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "MINUTE_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venvs\numeric_excel\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venvs\numeric_excel\Scripts\python.exe"
if not defined MINUTE_PYTHON if exist "%CD%\.venv\Scripts\python.exe" set "MINUTE_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined MINUTE_PYTHON for %%P in (python.exe) do set "MINUTE_PYTHON=%%~$PATH:P"
if not defined MINUTE_PYTHON goto failed
"%MINUTE_PYTHON%" -B -X utf8 -c "import tkinter, pandas, pyarrow, dolphindb; import minute_etf_basis.desktop"
if errorlevel 1 goto failed
if /i "%~1"=="--check" goto done
for %%P in ("%MINUTE_PYTHON%") do set "MINUTE_PYTHONW=%%~dpPpythonw.exe"
if not exist "%MINUTE_PYTHONW%" goto foreground
start "" "%MINUTE_PYTHONW%" -B -X utf8 -m minute_etf_basis.desktop
goto done

:foreground
"%MINUTE_PYTHON%" -B -X utf8 -m minute_etf_basis.desktop
if errorlevel 1 goto failed

:done
popd
exit /b 0

:failed
echo Set SWHY_DELTA1_PYTHON to a Python environment with Tk, pandas, pyarrow and DolphinDB SDK.
popd
if /i not "%~1"=="--check" pause
exit /b 1
