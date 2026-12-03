@echo off
setlocal
"D:\MASTER-CCSU\ccsu-pipeline\.venv\Scripts\python.exe" "D:\MASTER-CCSU\fetch_and_prepare.py" %*
exit /b %errorlevel%
