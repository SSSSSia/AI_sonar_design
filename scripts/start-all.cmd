@echo off
setlocal
rem Use Git Bash (not the WSL bash alias in System32).
set "GBASH=%ProgramFiles%\Git\bin\bash.exe"
if not exist "%GBASH%" set "GBASH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"
if not exist "%GBASH%" (
  echo [start-all] Git Bash not found.
  exit /b 1
)
rem Only an Explorer-launched cmd window opens a browser. A shell/IDE remains scriptable.
set "SONAR_EXPLORER="
if "%~1"=="" (
  powershell.exe -NoProfile -NonInteractive -Command "$owner=(Get-CimInstance Win32_Process -Filter ('ProcessId='+$PID)).ParentProcessId; $cmd=Get-CimInstance Win32_Process -Filter ('ProcessId='+$owner); if ((Get-Process -Id $cmd.ParentProcessId).ProcessName -eq 'explorer' -and $cmd.CommandLine -match '/c.+start-all\.cmd') { exit 0 }; exit 1"
  if not errorlevel 1 set "SONAR_EXPLORER=yes"
)
"%GBASH%" --noprofile --norc "%~dp0start-all.sh" %*
set "RESULT=%ERRORLEVEL%"
if "%SONAR_EXPLORER%"=="yes" (
  if "%RESULT%"=="0" (start "" "http://localhost:5173") else (pause)
)
exit /b %RESULT%
