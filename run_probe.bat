@echo off
start "" /B "D:\sanguo_daemon\.venv\Scripts\pythonw.exe" -B "D:\sanguo_daemon\tools\run_probe.py" --allow-self-window-input %*
exit /b %ERRORLEVEL%
