---
title: Enki Agent Control Center
emoji: ⚡
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
---

# Enki — وكيلك الشخصي المستقل + لوحة التحكم الويب (Enki Control Center)

وكيل ذكاء اصطناعي شخصي على تيليغرام مع **لوحة تحكم ويب مدمجة** لإدارة مزوّدي الذكاء الاصطناعي وتحديد **النموذج الأساسي وسلسلة الاحتياط التلقائي** دون تعديل ملفات أو إعادة تشغيل، بالإضافة إلى متصفح سحابي حقيقي (**Playwright Chromium**)، بيئة برمجة بايثون، ذاكرة دائمة (**SQLite**)، ومجدول تذكيرات ومراقبة أسعار.

## أبرز المزايا الجديدة
- 🎛️ **لوحة تحكم ويب مدمجة (`Enki Control Center`):** افتحها من أي متصفح أو عبر أمر `/panel` في تيليغرام بدخول تلقائي بضغطة واحدة.
- 🔑 **دعم متعدد المزوّدين + تدوير المفاتيح:** **Google Gemini**، **Groq**، **OpenRouter**، **Cerebras**، و **OpenAI / Custom** (يدعم DeepSeek و xAI و Ollama) مع إمكانية إضافة عدة مفاتيح لكل مزوّد.
- 🛡️ **أساسي + احتياطي تلقائي بدون توقف:** اختر النموذج الأساسي ورتّب قائمة الاحتياط؛ وعند انتهاء الحصة (`429`) أو أي خطأ يتحوّل البوت تلقائياً خلال أجزاء من الثانية للاحتياطي مع بقاء جميع الأدوات شغالة.
- 🧪 **اختبار الاتصال + جلب النماذج الحية + محادثة تجربة من الويب.**
- 🟢 **جاهز للعمل 24/7 مجاناً** على **Hugging Face Spaces (Docker — 16 GB RAM)** مع رابط `/health` لإبقائه مستيقظاً دائماً.

---

## التشغيل المجاني 24/7 (Hugging Face Spaces + cron-job.org)

1. أنشئ حساباً مجانياً في [huggingface.co/spaces](https://huggingface.co/spaces) واضغط **Create new Space**.
2. اختر:
   - **SDK:** `Docker` (Blank template)
   - **Hardware:** `CPU basic (2 vCPU · 16 GB RAM · Free)`
   - **Visibility:** `Public` (أسهل مع `cron-job.org`؛ لوحة التحكم نفسها محمية بكلمة مرور + جلسة مشفرة!).
3. من **Settings → Variables and secrets** أضف كـ **Secrets**:
   - `TELEGRAM_BOT_TOKEN`
   - `PANEL_PASSWORD` (كلمة مرور قوية للوحة التحكم)
   - `GEMINI_API_KEY` (ويمكنك إضافة باقي المزوّدين لاحقاً من لوحة التحكم نفسها!)
   - `ALLOWED_USER_ID` = رقم حسابك في تيليغرام
4. ادفع هذا المستودع للـ Space (أو اربطه عبر Git) وانتظر البناء دقيقتين.
5. **لإبقائه شغالاً 24/7 بلا نوم:** افتح [cron-job.org](https://cron-job.org) المجاني وأضف Cron Job يزور الرابط:
   `https://<your-user>-<your-space>.hf.space/health`
   كل **30 دقيقة**.
6. أرسل `/panel` لبوت إنكي في تيليغرام للدخول بضغطة واحدة للوحة التحكم!

---

## التشغيل المحلي / Docker VPS
```bash
docker build -t enki-agent .
docker run -d --restart always -p 7860:7860 --env-file .env -v $(pwd)/data:/app/data enki-agent
```
