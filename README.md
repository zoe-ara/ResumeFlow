# بستهٔ انتقال مسیر جذب داخلی JobVision

این بسته فقط برای افزودن به پروژهٔ موجود سرور است. به دلیل نبود دسترسی به کدِ سرور، فایل اصلی collector را حدس نزده و تغییر نداده‌ایم.

## تضمین‌های کد

- تنها `MATCH_FOR_HR_REVIEW` واجد ارسال است؛ `UNCLEAR` و `NO_MATCH` پیش از هر رزرو یا فراخوانی خارج می‌شوند.
- `COMPANY_WORKFLOW_SEND_ENABLED=false` پیش‌فرض است. تا وقتی صریحاً `true` نشود، حتی رکورد idempotency هم ساخته نمی‌شود و هیچ فرم داخلی ارسال نخواهد شد.
- پیش از هر ارسال واقعی، یک رکورد metadata-only با `application_id` یکتا در PostgreSQL رزرو می‌شود. تکرار هرگز ارسال نمی‌شود.
- نتیجهٔ مبهم یا خطا پس از رزرو، `manual_review` می‌شود و retry خودکار ندارد.
- فقط `issue_id` و `issue_url` تأییدشده ذخیره می‌شوند. PDF، تلفن، ایمیل، CV خام، پاسخ API و گزارش AI نه log می‌شوند و نه PostgreSQL.
- gateway از page/context مجازِ موجود Playwright استفاده می‌کند: لاگین، کوکی، CAPTCHA یا کنترل دسترسی را مدیریت/دور نمی‌زند.

## انتقال کم‌خطر

1. ابتدا کل پوشه را به یک مسیر موقت روی سرور منتقل کنید؛ جایگزینِ `app/` موجود نکنید.
2. از داخل ریشهٔ پروژه، migration را با روش migration فعلی پروژه اعمال کنید. اگر پروژه ابزار migration ندارد، این دستور metadata-only است:

```bash
docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < /path/to/004_company_workflow_deliveries.sql
```

3. `app/company_workflow.py` را در app موجود کپی کنید. dependency موجود باید `asyncpg` و Playwright async باشد؛ در غیر این صورت adapter database/browser همان پروژه را به دو Protocol این ماژول وصل کنید.
4. فقط در نقطه‌ای که verdict AI و PDF دانلودشده آماده‌اند، این اتصال را اضافه کنید (با pool و page موجود):

```python
workflow = CompanyWorkflow(
    CompanySettings.from_env(),
    AsyncpgDeliveryStore(pool),
    PlaywrightCompanyGateway(existing_authorized_page, CompanySettings.from_env()),
)
result = await workflow.dispatch(
    ai_verdict,
    ResumeForDelivery(application_id, job_title, cv_detail, application_details, ai_report, pdf_path),
)
```

نکته: `existing_authorized_page` باید از همان context دستی Chromium/noVNC باشد. هیچ browser/context جدیدی برای احراز هویت نسازید.

5. خطوط زیر را در `.env` نگه دارید یا اضافه کنید. خط دوم را تا تأیید تست کنترل‌شده، `false` نگه دارید:

```ini
COMPANY_WORKFLOW_ENABLED=true
COMPANY_WORKFLOW_SEND_ENABLED=false
COMPANY_CREATE_ISSUE_URL=http://<internal-server-host>:<port>/secure/CreateIssue.jspa
COMPANY_PROJECT_ID=<internal-project-id>
COMPANY_ISSUE_TYPE_ID=<internal-issue-type-id>
COMPANY_PRIORITY_LABEL=خیلی مهم
COMPANY_REQUESTING_UNIT_LABEL=اداری
COMPANY_COMMENT_LEVEL_LABEL=همه کاربران
```

مقادیر واقعی سرور داخلی (آدرس/پورت) و شناسه‌های پروژه/نوع کار فقط در `.env` نگه داشته شوند، نه در این فایل یا کد.

## متغیرهای محیطی دیگر که باید در `.env` تنظیم شوند

- `LAN_BIND_IP`: آدرس IP شبکهٔ داخلی سرور که `docker-compose.yml` پورت‌های noVNC و پنل را به آن bind می‌کند.
- `MONTHLY_BONUS_BASE_URL`, `MONTHLY_BONUS_PARENT_KEY`, `MONTHLY_BONUS_PARENT_ID`: آدرس سرور داخلی و شناسه‌های کار والد که `monthly_bonus/run.py` در زمان اجرا از محیط می‌خواند؛ هیچ‌کدام در کد hardcode نشده‌اند.
- `DIVAR_CHAT_REPLY_TEXT`: متن واقعی پاسخ خودکار دیوار (شامل نام شرکت و شماره تماس واقعی)؛ مقدار پیش‌فرض در کد فقط placeholder است.

## بررسی پیش از استقرار

در پوشهٔ انتقال‌یافته و بدون restart/recreate:

```bash
python3 -m py_compile app/company_workflow.py
python3 -m pytest -q tests/test_company_workflow.py
```

## تست کنترل‌شدهٔ پیشنهادی قبل از اولین ارسال

یک application آزمایشی از قبل تعیین کنید، در مرورگر دستی صفحهٔ ایجاد کار را باز بگذارید، و نخست با `COMPANY_WORKFLOW_SEND_ENABLED=false` فقط مسیر eligibility را بررسی کنید. سپس با اجازهٔ صریح، برای همان application یک ارسال واحد انجام دهید و صفحهٔ کار، PDF پیوست، comment کامل و یک ردیف `completed` دارای issue_id/url را بازبینی کنید. اگر URL/شناسه تأیید نشد، باید `manual_review` شود و دوباره ارسال نگردد.
