@echo off
REM Eventos de alto impacto (CENS) - servidor local
cd /d "%~dp0"
echo Abriendo http://127.0.0.1:8010 ...
start "" "http://127.0.0.1:8010"
python manage.py runserver 127.0.0.1:8010 --noreload
