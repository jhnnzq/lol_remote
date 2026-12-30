@echo off
cd /d "%~dp0"
pip install -r requirements.txt -q
python lol_remote.py
pause
