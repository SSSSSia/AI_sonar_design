@echo off
setlocal
call "%~dp0start-all.cmd" --stop %*
exit /b %errorlevel%
