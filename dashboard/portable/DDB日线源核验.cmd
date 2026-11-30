@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0dashboard\check_ddb_sources.ps1" %*
set "DELTA1_DDB_CHECK_EXIT=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %DELTA1_DDB_CHECK_EXIT%
