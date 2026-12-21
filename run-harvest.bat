@echo off
cd /d "D:\Jop Hunter\auto-job-agent"
".venv\Scripts\python.exe" src\harvester_main.py >> logs\harvester_scheduled.log 2>&1
