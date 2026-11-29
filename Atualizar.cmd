@echo off
cd /d "%~dp0"
git pull --ff-only && (call "%~dp0Instalar.cmd") || (echo. & echo Nao consegui atualizar. & pause)
