@echo off
rem Run nx2flow-posters from this folder on Windows.
rem Usage: nx2posters.cmd "E:\nx2-flow\games"
setlocal
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0nx2posters.py" %*
) else (
  python "%~dp0nx2posters.py" %*
)
exit /b %errorlevel%
