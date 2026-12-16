@echo off
setlocal DisableDelayedExpansion
call "%~dp0account_daily_pnl\start.cmd" --resend-ui %*
exit /b %errorlevel%
