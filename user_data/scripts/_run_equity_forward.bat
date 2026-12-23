@echo off
cd /d "C:\Users\fs2023\Documents\freqtrade"
".venv\Scripts\python.exe" user_data\scripts\equity_forward.py >> user_data\logs\equity_forward.log 2>&1
