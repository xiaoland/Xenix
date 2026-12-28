@echo off
setlocal
cd /d "%~dp0..\.."
set "XENIX_APP_HOME=%CD%\.runtime\staging"
set "XENIX_ENV=development"
set "XENIX_CONSUMER_API_URL=https://xenix-stg.hadream.ltd"
set "XENIX_CONSUMER_GATEWAY_URL=https://xenix-stg-ai.hadream.ltd"
set "OTEL_SDK_DISABLED=true"
set "XENIX_OTEL_EXPORT_TRACES=false"
set "XENIX_OTEL_EXPORT_METRICS=false"
set "XENIX_OTEL_EXPORT_LOGS=false"
.venv\Scripts\python.exe scripts\run_consumer.py
