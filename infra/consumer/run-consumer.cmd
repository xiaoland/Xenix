@echo off
setlocal
cd /d "%~dp0..\.."
if not defined XENIX_TARGET exit /b 2
set "XENIX_APP_HOME=%CD%\.runtime\%XENIX_TARGET%"
set "XENIX_ENV=development"
set "XENIX_CONSUMER_API_URL="
set "XENIX_CONSUMER_GATEWAY_URL="
for /f "delims=" %%i in ('.venv\Scripts\python.exe infra\consumer\ops\target.py api') do set "XENIX_CONSUMER_API_URL=%%i"
for /f "delims=" %%i in ('.venv\Scripts\python.exe infra\consumer\ops\target.py gateway') do set "XENIX_CONSUMER_GATEWAY_URL=%%i"
if not defined XENIX_CONSUMER_API_URL exit /b 2
if not defined XENIX_CONSUMER_GATEWAY_URL exit /b 2
set "OTEL_SDK_DISABLED=true"
set "XENIX_OTEL_EXPORT_TRACES=false"
set "XENIX_OTEL_EXPORT_METRICS=false"
set "XENIX_OTEL_EXPORT_LOGS=false"
.venv\Scripts\python.exe scripts\run_consumer.py
