@echo off
rem The ChatGPT sign-in bot on its own (romva hub starts it by itself, so only for use without the app).
rem It watches every Chrome with a DevTools port; when ChatGPT signs out it clicks Log in, types the email
rem and presses Enter. A password / code / authenticator step: it stops (no retries). Log: %APPDATA%\RomvaHub\chatgpt-login.log
cd /d "%~dp0"
python -c "import websocket" 2>nul || python -m pip install "websocket-client>=1.6"
python -m romvahub_app.chatgpt_login %*
pause
