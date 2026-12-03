@echo off
setlocal
"D:\MASTER-CCSU\ccsu-pipeline\.venv\Scripts\python.exe" "D:\MASTER-CCSU\telegram_bot\fetch_and_prepare.py" %*
exit /b %errorlevel%
