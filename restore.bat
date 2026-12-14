@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title بازگردانی بکاپ پنل

if not exist "runtime\python.exe" (
    echo [خطا] پایتون داخلی پیدا نشد: runtime\python.exe
    echo پوشه runtime باید در کنار فایل restore.bat باشد.
    echo اگر پوشه را جابه‌جا کرده‌اید، کل پوشه پروژه را همراه هم کپی کنید.
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"

"runtime\python.exe" "tools\restore.py" %*
set "EXIT_CODE=%ERRORLEVEL%"

if "%EXIT_CODE%"=="2" (
    echo.
    pause
    exit /b 2
)

if not "%EXIT_CODE%"=="0" (
    echo.
    echo بازگردانی با خطا متوقف شد. پیام بالا را بخوانید یا از پنجره عکس بگیرید.
    pause
)

exit /b %EXIT_CODE%
