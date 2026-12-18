@echo off
setlocal DisableDelayedExpansion
call "%~dp0account_daily_pnl\start.cmd" --rerun-ui
exit /b %errorlevel%
