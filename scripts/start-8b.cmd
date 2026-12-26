@echo off
setlocal
set "SONAR_MODEL_ROUTE=siliconflow-8b"
set "SONAR_CLOUD_EMBEDDINGS=0"
call "%~dp0start-all.cmd" %*
exit /b %ERRORLEVEL%
