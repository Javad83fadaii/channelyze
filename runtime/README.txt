# Runtime (Python portable for Windows 64-bit)

این پوشه، پایتون همراه پروژه است تا کاربر نهایی نیازی به نصب پایتون نداشته باشد.
هیچ‌کدام از فایل‌های این پوشه را دستی تغییر ندهید.

## نسخه‌ها

- Python 3.12.8 (Windows embeddable package, amd64)
- Django 5.2.9 LTS
- asgiref 3.13.0, sqlparse 0.6.1, tzdata 2026.6
- openpyxl 3.1.5 (خواندن فایل اکسل کلیدواژه‌ها)
- et_xmlfile 2.0.0 (وابستگی خالص‌پایتون openpyxl)

## نحوه ساخت (برای به‌روزرسانی در آینده)

1. فایل `python-3.12.8-embed-amd64.zip` را از python.org دانلود و در همین پوشه باز کنید.
2. فایل `python312._pth` را به شکل زیر تغییر دهید:

   ```
   python312.zip
   .
   Lib
   Lib\site-packages
   import site
   ```

3. پکیج‌ها را با pip دانلود کنید (روی هر سیستمی، چون wheelها خالص پایتون هستند):

   ```
   pip download --no-deps --only-binary :all: -d wheels Django==5.2.9 asgiref==3.13.0 sqlparse==0.6.1 tzdata==2026.6 openpyxl==3.1.5 et_xmlfile==2.0.0
   ```

4. محتوای هر wheel را داخل `Lib\site-packages` باز کنید.
5. `python.exe` باید در همین پوشه (کنار start.bat) باشد.

پکیج `tzdata` لازم است چون ویندوز دیتابیس منطقه زمانی ندارد.
