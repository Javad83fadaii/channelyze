@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title به‌روزرسانی پنل

if "%~1"=="" (
    echo فایل zip نسخه جدید را روی همین فایل update.bat بکشید،
    echo یا آن را به شکل زیر اجرا کنید:
    echo     update.bat "C:\path\to\new-version.zip"
    pause
    exit /b 1
)

if not exist "runtime\python.exe" (
    echo [خطا] پایتون داخلی پیدا نشد: runtime\python.exe
    echo پوشه runtime باید در کنار فایل update.bat باشد.
    echo اگر پوشه را جابه‌جا کرده‌اید، کل پوشه پروژه را همراه هم کپی کنید.
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"

echo در حال به‌روزرسانی پنل...
echo اگر مهاجرت دیتابیس طولانی باشد، پیام‌های پیشرفت هر چند ثانیه نمایش داده می‌شود.
"runtime\python.exe" "tools\update.py" "%~1" --engine windows
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo به‌روزرسانی کامل نشد. اگر پیام «بازگردانی» دیدید، نسخه قبلی سالم است.
    echo پیام بالا را بخوانید یا از پنجره عکس بگیرید.
    pause
)

exit /b %EXIT_CODE%
