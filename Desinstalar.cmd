@echo off
cd /d "%TEMP%"
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File "%~dp0installer\uninstall.ps1"
