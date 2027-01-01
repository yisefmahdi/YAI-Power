<div align="center">
  <img src="static/favicon.png" alt="YAI Power Logo" width="88" height="88" />
  <h1>YAI Power</h1>
  <p><strong>تطبيق محلي لنظام Windows لقياس استهلاك اللابتوب من الكهرباء بدقة، وحساب التكلفة، ومراقبة وإغلاق التطبيقات الخلفية بتصميم مستوحى من Apple.</strong></p>
  <p>
    <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20(64--bit)-0071E3?style=flat-square" />
    <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-34C759?style=flat-square" />
    <img alt="License" src="https://img.shields.io/badge/License-MIT-5856D6?style=flat-square" />
    <img alt="Offline" src="https://img.shields.io/badge/Mode-Local%20%26%20Offline-FF9500?style=flat-square" />
  </p>
  <p>
    <a href="https://github.com/yisefmahdi/YAI-Power/releases/download/v1.0.1/YAI.Power.exe">
      <img alt="Download YAI Power.exe" src="https://img.shields.io/badge/Download-YAI_Power.exe_(v1.0.1)-34C759?style=for-the-badge&logo=windows&logoColor=white" />
    </a>
  </p>
  <p>
    <strong><a href="https://github.com/yisefmahdi/YAI-Power/releases/download/v1.0.1/YAI.Power.exe">⬇️ تحميل مباشر: YAI Power.exe (14.4 MB)</a></strong>
    ·
    <a href="https://github.com/yisefmahdi/YAI-Power/releases/tag/v1.0.1">صفحة الإصدار v1.0.1</a>
  </p>
</div>

---

## ✨ أبرز المزايا

### 1. الطاقة (`/`) — قياس مباشر وحساب التكلفة
- قراءة حية كل ثانية من حساسات Windows الأصلية:
  - **المعالج (CPU):** عبر `Intel RAPL` (`pdh.dll`) مع تقدير ذكي بديل لأجهزة AMD أو الأنظمة التي لا تدعم RAPL.
  - **كرت الشاشة (GPU):** فحص حالة الطاقة أولاً عبر `cfgmgr32.dll` (`DEVPKEY_Device_PowerData`) بدون إيقاظ الكرت من وضع السكون `D3` (صفر استهلاك خفي على أجهزة Optimus)، وقراءة `nvidia-smi` فقط عند تشغيل الكرت فعلياً.
  - **الشاحن والبطارية:** عبر `powrprof.dll` (`CallNtPowerInformation`) بمطابقة تامة مع قراءات `HWiNFO64`.
- **معايرة تلقائية ذكية** لاستهلاك الشاشة واللوحة وباقي القطع عند العمل على البطارية.
- حساب السحب الفعلي من الحائط (`AC`) مع كفاءة الشاحن القابلة للتخصيص (الافتراضي `88%` للشواحن الأصلية).
- **إعادة حساب فورية تلقائية** للتكلفة في كل الصفحات فور تغيير سعر الكيلوواط (`kWh`) والعملة.
- حفظ تلقائي كل 10 ثوانٍ للجلسة الحالية والإجماليات اليومية والتراكمية في `data.json` (محلياً على جهازك فقط).
- **حاسبة تكلفة سريعة** (ساعة / يوم / شهر / سنة) + **سجل الجلسات** مع تصدير `CSV` متوافق مع Excel بالعربية.

### 2. التطبيقات الخلفية (`/apps`) — إغلاق كامل وآمن
- تجميع العمليات حسب اسم التطبيق مع نظام إشارة ألوان واضح:
  - **أخضر:** شغّال ومفتوح (أو مصغّر على شريط المهام — لا يُغلق أبداً).
  - **أصفر:** شغّال في الخلفية فقط بدون نافذة.
  - **أحمر:** نظام وأدوات محمية (مثل `explorer.exe`, `svchost.exe`, `dwm.exe`, `Defender`, `nvidia-smi.exe` — مقفلة ولا يمكن إغلاقها).
- مفتاح **Apple Switch** بجانب كل تطبيق لمراقبته وإغلاق **جميع عملياته الفرعية تلقائياً** بعد مهلة انتظار قابلة للتعديل (`2–60` ثانية).
- نافذة تأكيد **Apple Alert** قبل الإغلاق اليدوي مع حساب العمليات والذاكرة التي ستتحرر.
- يعمل مراقب التطبيقات في `Thread` مستقل تماماً حتى لا يبطئ قياس الطاقة.

### 3. تحليل البيانات (`/analytics`) — رسوم أعمدة ومنحنيات تفاعلية
- قسمان منفصلان: **تحليل استهلاك الطاقة** و**تحليل البرامج**.
- تبديل سلس بين **`يومي` (24 ساعة)** | **`أسبوعي` (7 أيام)** | **`شهري` (30 يوماً)**.
- أنماط رسم متعددة: **`أعمدة + منحنى`** | **`أعمدة فقط`** | **`منحنى فقط`** مع نافذة تفاصيل تفاعلية (`Hover Tooltip`).
- مقارنة حقيقية للواط والرام **قبل وبعد إغلاق التطبيقات** + سلوك تشغيل كل برنامج (مفتوح مقابل بالخلفية).

### 4. تجربة مستخدم بأسلوب Apple
- وضع **فاتح (Apple Light)** و**داكن (True OLED Dark)** متزامنان بين كل الصفحات.
- شريط تنقل علوي زجاجي مثبّت ومتجاوب بالكامل (`Desktop` / `Tablet` / `Mobile`).
- خطوط عربية واضحة بأسلوب `SF Pro / SF Arabic` (`Inter` + `IBM Plex Sans Arabic` + `Cairo` كبديل أوفلاين).

---

## 📁 هيكل المشروع

```text
YAI-Power/
├── server.py                  # الخادم المحلي وقراءة الحساسات ومراقب التطبيقات
├── templates/
│   ├── index.html             # صفحة الطاقة الرئيسية (/)
│   ├── apps.html              # صفحة مراقبة التطبيقات الخلفية (/apps)
│   └── analytics.html         # صفحة تحليل البيانات (/analytics)
├── static/
│   ├── style.css              # نظام التصميم المتجاوب (Light / Dark)
│   ├── app.js                 # منطق صفحة الطاقة والمنحنى المباشر
│   ├── apps.js                # منطق مراقبة وإغلاق التطبيقات
│   ├── analytics.js           # محرك الرسوم التفاعلية (Bars + Bezier Curve)
│   └── favicon.png            # أيقونة التطبيق
├── app.ico                    # أيقونة Windows لملف EXE والاختصار
├── start.bat                  # تشغيل سريع مع نافذة متابعة
├── run_silent.vbs             # تشغيل صامت في الخلفية بدون نافذة CMD
├── enable_auto_start.bat      # تفعيل التشغيل التلقائي عند إقلاع Windows
├── disable_auto_start.bat     # إلغاء التشغيل التلقائي
├── build.bat                  # بناء ملف YAI Power.exe مستقل عبر PyInstaller
├── version_info.txt           # بيانات الإصدار والناشر داخل ملف EXE
├── requirements.txt           # الاعتماديات المطلوبة
├── LICENSE                    # رخصة MIT
└── README.md
```

---

## 🚀 التشغيل من الكود المصدري

### المتطلبات
- Windows 10 / 11 (64-bit)
- Python 3.10 أو أحدث

### الخطوات
```bash
git clone https://github.com/yisefmahdi/YAI-Power.git
cd YAI-Power
pip install -r requirements.txt
python server.py
```
ثم افتح المتصفح على: `http://127.0.0.1:5055`

- **لتشغيل صامت في الخلفية:** شغّل `run_silent.vbs`.
- **لتفعيل التشغيل التلقائي مع Windows:** شغّل `enable_auto_start.bat`.
- **لإيقاف التشغيل التلقائي:** شغّل `disable_auto_start.bat`.

---

## 📦 بناء نسخة Windows مستقلة (`YAI Power.exe`)

```bash
pip install pyinstaller
build.bat
```
سيتم إنشاء الملف التنفيذي المستقل داخل مجلد `dist\YAI Power.exe` — يعمل على أي جهاز Windows بدون الحاجة لتثبيت Python.

> **ملاحظة:** ملف `data.json` لا يُرفع إلى GitHub أبداً (مستثنى في `.gitignore`)، ويبقى محفوظاً محلياً على جهاز كل مستخدم فقط.

---

## ⚖️ الترخيص

هذا المشروع مرخّص تحت رخصة [MIT](LICENSE).

---

<div align="center">
  <p>تطوير: <strong>Yousef Mahdi</strong></p>
  <p>
    <a href="https://yai.kulshy.online/">🌐 الموقع الشخصي</a> ·
    <a href="https://www.instagram.com/yai0z">📸 إنستغرام</a> ·
    <a href="https://www.linkedin.com/in/yousef-mahdi-3429b041b/">💼 لينكدإن</a>
  </p>
</div>
