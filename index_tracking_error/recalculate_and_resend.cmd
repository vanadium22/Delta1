@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "TRACKING_PYTHON=%SWHY_DELTA1_PYTHON%"
if not defined TRACKING_PYTHON if exist "D:\conda\envs\swhy_delta1\python.exe" set "TRACKING_PYTHON=D:\conda\envs\swhy_delta1\python.exe"
if not defined TRACKING_PYTHON set "TRACKING_PYTHON=python.exe"
"%TRACKING_PYTHON%" -B -X utf8 -m index_tracking_error.oci_correction
set "RESULT=%errorlevel%"
popd
pause
exit /b %RESULT%
