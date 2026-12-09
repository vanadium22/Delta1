@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "TRACKING_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined TRACKING_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "TRACKING_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined TRACKING_PYTHON for %%P in (python.exe) do set "TRACKING_PYTHON=%%~$PATH:P"
if not defined TRACKING_PYTHON goto failed
if /i "%~1"=="--help" goto foreground
for %%P in ("%TRACKING_PYTHON%") do set "TRACKING_PYTHONW=%%~dpPpythonw.exe"
if not exist "%TRACKING_PYTHONW%" goto failed
start "" "%TRACKING_PYTHONW%" -X utf8 -m index_tracking_error serve --open %*
set "TRACKING_RESULT=%errorlevel%"
popd
exit /b %TRACKING_RESULT%

:foreground
"%TRACKING_PYTHON%" -X utf8 -m index_tracking_error serve --help
set "TRACKING_RESULT=%errorlevel%"
popd
exit /b %TRACKING_RESULT%

:failed
echo Set SWHY_DELTA1_PYTHON to an installed python.exe with pythonw.exe in the same folder.
popd
exit /b 1
