# ابزارهای فال‌گوش

هر سه ابزار با **توکن API** کار می‌کنند. توکن را در پنل از مسیر «تنظیمات ← توسعه‌دهنده» بسازید و فقط دسترسی‌هایی را که لازم است بدهید. هیچ‌کدام از این ابزارها نمی‌توانند ضبطی را حذف کنند یا فایل صوتی را بخوانند.

| ابزار | دسترسی پیشنهادی توکن |
|---|---|
| CLI | `meetings:read`، `meetings:ask`، `meetings:create`، `series:read` |
| سرور MCP | `meetings:read`، `meetings:ask`، `series:read` |
| افزونهٔ Chrome | فقط `meetings:create` |

تا وقتی سرور گواهی خودامضا دارد، دو راه دارید:
- گواهی `falgoosh-ca.crt` را در ویندوز در بخش «Trusted Root Certification Authorities» نصب کنید.
- یا برای CLI و MCP مقدار `FALGOOSH_INSECURE=1` را بگذارید.

## CLI

به Python 3.10 یا جدیدتر نیاز دارد و بستهٔ اضافه‌ای لازم ندارد.

```bash
export FALGOOSH_URL=https://falgoosh.example.com
export FALGOOSH_TOKEN=fgk_...
python falgoosh_cli.py list
python falgoosh_cli.py show 12
python falgoosh_cli.py search "بودجه"
python falgoosh_cli.py ask "چه تصمیمی دربارهٔ انتشار گرفتیم؟" --series "جلسهٔ هفتگی"
python falgoosh_cli.py upload meeting.m4a --kind meeting --title "جلسهٔ هفتگی" --wait
python falgoosh_cli.py events --after 0
```

در PowerShell به‌جای `export` از `$env:FALGOOSH_URL = "..."` استفاده کنید.

## سرور MCP

این سرور محلی است و از طریق stdio به Claude Code، Claude Desktop، Cursor و Codex وصل می‌شود.

```bash
claude mcp add falgoosh --env FALGOOSH_URL=https://falgoosh.example.com --env FALGOOSH_TOKEN=fgk_... -- python /path/to/falgoosh_mcp.py
```

تنظیم Claude Desktop و Cursor و Codex در توضیح بالای فایل `falgoosh_mcp.py` آمده است.

ابزارهایی که در اختیار دستیار می‌گذارد:
- `list_recordings`
- `get_recording`
- `search`
- `ask`
- `list_series`
- `open_action_items`

## افزونهٔ Chrome

1. صفحهٔ `chrome://extensions` را باز کنید و **Developer mode** را روشن کنید.
2. **Load unpacked** را بزنید و پوشهٔ `chrome-extension` را انتخاب کنید.
3. روی آیکون فال‌گوش بزنید و آدرس سرور و توکن را وارد کنید. مرورگر اجازهٔ دسترسی به همان آدرس را می‌پرسد.
4. اگر می‌خواهید صدای خودتان هم ضبط شود، یک بار روی «اجازهٔ میکروفون» بزنید.
5. در تب جلسه (Google Meet، Skyroom یا هر سایت دیگر) روی «ضبط این تب» بزنید. با «توقف و فرستادن»، فایل به حساب شما می‌رود.

نکته‌ها:
- ضبط بعد از ۹۰ دقیقه یا ۳۰۰ مگابایت خودکار متوقف می‌شود.
- اگر فرستادن شکست بخورد، فایل در پوشهٔ Downloads ذخیره می‌شود تا آن را در پنل بارگذاری کنید.
