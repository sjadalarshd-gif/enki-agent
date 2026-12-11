# Enki — وكيلك الشخصي المستقل على تيليغرام (مثل Instinct)

وكيل ذكاء اصطناعي شخصي يعمل عبر تيليغرام مع متصفح سحابي حقيقي (**Playwright Chromium**)، بيئة برمجة بايثون، ذاكرة دائمة (**SQLite**)، مجدول تذكيرات ومراقبة أسعار، ودعم الرسائل الصوتية والصور والملفات.

## النشر 24/7 بعد رفع المستودع على GitHub

> ⚠️ **تنبيه مهم:** لا تضع مفاتيحك أبداً داخل ملفات الكود؛ أضفها فقط في قسم **Environment Variables** داخل منصة الاستضافة.

### الخيار 1: Railway (الأسهل والأستقر 24/7)
1. افتح [railway.com](https://railway.com) وسجّل الدخول بحساب GitHub.
2. اضغط **New Project → Deploy from GitHub repo** واختر هذا المستودع (`enki-agent`).
3. سيقرأ Railway ملف `Dockerfile` و`railway.json` تلقائياً.
4. من تبويب **Variables** أضف المتغيرات الموجودة في `.env.example`:
   - `TELEGRAM_BOT_TOKEN`
   - `GEMINI_API_KEY`
   - `ALLOWED_USER_ID=1651036234`
   - `TIMEZONE=Asia/Baghdad`
   - `PREFERRED_MODEL=gemini-4-hydrogen`
   - `THINKING_LEVEL=LOW`
5. *(مهم)* أوقف أي نسخة قديمة شغالة من البوت قبل تشغيل النسخة السحابية حتى لا يحدث تعارض `getUpdates`.

### الخيار 2: Render / Koyeb / VPS Docker
- يدعم المشروع تلقائياً خادم صحة `/health` عند وجود متغير `PORT` (لمنصات الويب مثل Render/Koyeb)، ويعمل أيضاً كـ Docker container على أي VPS:
  ```bash
  docker build -t enki-agent .
  docker run -d --restart always --env-file .env -v $(pwd)/data:/app/data enki-agent
  ```
