@echo off
REM Double-click to start the NC Housing Recommender, then open http://127.0.0.1:5000
cd /d "%~dp0"
python -m pip install -q -r requirements.txt
start "" http://127.0.0.1:5000
python app.py
pause
