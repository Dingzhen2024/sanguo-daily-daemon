@echo off
set MODE=%1
if "%MODE%"=="" set MODE=shadow
shift
set ARGS=%1 %2 %3 %4 %5 %6 %7 %8 %9
start "" /B "D:\sanguo_daemon\.venv\Scripts\pythonw.exe" -B "D:\sanguo_daemon\main.py" --mode %MODE% %ARGS%
exit /b %ERRORLEVEL%
