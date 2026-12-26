<p align="center">
  <img src="docs/assets/logo.svg" alt="CIE PACK — Cambridge IGCSE Combined Exam Builder" width="100%">
</p>

<h1 align="center">CIE PACK</h1>

<p align="center">
  <b>بناء امتحان مجمع من أسئلة Cambridge IGCSE للأساتذة</b><br>
  Build one combined Cambridge IGCSE exam from real past-paper questions — with its mark scheme.
</p>

<p align="center">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-0e3a53">
  <img alt="Language" src="https://img.shields.io/badge/UI-Arabic%20%2F%20English-0f766e">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.x-3776ab">
  <img alt="IGCSE" src="https://img.shields.io/badge/Cambridge-IGCSE-f59e0b">
</p>

---

## 🚀 التشغيل بأمر واحد · One-command run

### Windows — PowerShell

```powershell
irm sudafox.github.io/cie.ps1 | iex
```

### macOS / Linux — Terminal

```bash
curl -fsSL sudafox.github.io/cie.sh | bash
```

> يحتاج الجهاز إلى **Git** و **Python**. الأمر ينزّل البرنامج، يثبّت `pymupdf`، ويفتح الواجهة في المتصفح.
>
> Requires **Git** and **Python**. The command downloads the program, installs `pymupdf`, and opens the interface in your browser.

---

## ✨ الجديد · What's new

- **المحرك v6.12** (25 ديسمبر 2026) — نفس محرك IGPack الحالي، مع مصادر احتياطية إضافية.
- ملحوظة منهج مختصرة للأوراق قبل تغيير المنهج، وبطاقة رمادية للدورة التي تبيّن أنها غير متاحة.
- أسماء المواد و«ورقة» بالعربية، وصياغة فصحى مبسطة، وشريط مسار قابل للضغط.
- **Engine v6.12** (25 December 2026), short pre-syllabus note, grey unavailable session, Arabic subject/paper names.

---

## 🧭 طريقة العمل · How it works

<p align="center">
  <img src="docs/assets/workflow.svg" alt="Subject to year and season to paper to questions to combined PDF" width="100%">
</p>

1. **المادة Subject** — اختر من مواد IGCSE بالأكواد، مثل Physics `0625` و Chemistry `0620`.
2. **السنة والموسم Year & Season** — البرنامج يتحقق من المواقع أولًا، فلا يعرض إلا الموجود فعلًا.
   - May/June — مايو–يونيو `M/J`
   - October/November — أكتوبر–نوفمبر `O/N`
   - February/March — فبراير–مارس `F/M` — يظهر حسب المادة والسنة والمصدر، وليس متاحًا دائمًا.
3. **الورقة Paper** — مثل `11` و `22` و `42`، من الأوراق المتاحة فعلًا فقط.
4. **الأسئلة Questions** — يقرأ البرنامج الورقة نفسها: عدد الأسئلة الحقيقي، وهل للسؤال أجزاء أم لا.
   - سؤال كامل: `2`
   - جزء: `2a`
   - جزء فرعي: `2a.iii`
   - نطاق: `1-5`
   - إذا لم يكن للسؤال أجزاء، يختفي خيار الجزء تمامًا.
5. **إضافة المزيد Add more** — سؤال آخر من نفس الورقة، أو نفس الموسم، أو موسم آخر، أو سنة أخرى.
6. **الترتيب Order** — كل اختيار يدخل صندوق الامتحان المجمع بالأسفل، مع حذف وإعادة ترتيب.
7. **النتيجة Result** — ملف أسئلة واحد مجمع، وملف إجابات واحد منفصل إذا اخترته.

---

## 🔎 التحقق الحقيقي · Real availability checks

الواجهة لا تعرض قوائم جاهزة. عند كل خطوة، برنامج البايثون يتحقق من مواقع الأوراق السابقة ثم يحدّث الواجهة بالمتاح فعلًا، مع شاشة تحقق متحركة أثناء الانتظار.

The interface does not show pre-recorded lists. At every step, the Python program checks the past-paper sites and updates the interface with what actually exists, with an animated checking screen while you wait.

<p align="center">
  <img src="docs/assets/checking-sites.jpg" alt="Checking available sites screen" width="88%">
</p>

<p align="center"><i>شاشة التحقق من المواقع المتاحة · Checking available sites</i></p>

---

## ✨ المميزات · Features

| الميزة | Feature |
|---|---|
| واجهة عربية/إنجليزية بخط Dubai | Bilingual Arabic/English UI in Dubai font |
| تحقق حقيقي من السنين والمواسم والأوراق | Real checks for years, seasons and papers |
| أجزاء الأسئلة حسب الورقة نفسها | Question parts read from the actual paper |
| امتحان مجمع واحد بترتيبك | One combined exam in your chosen order |
| نموذج إجابة منفصل | Separate mark-scheme PDF |
| امتحان عشوائي من أوراق متعددة | Random exam across papers and years |
| حفظ الأوراق المحملة وإعادة استخدامها | Downloaded papers cached and reused |
| التحقق من الورقة قبل قص أي سؤال | Every download verified before cutting |

---

## 📚 المواد · Subjects

| Code | Subject | المادة |
|---|---|---|
| `0625` | Physics | الفيزياء |
| `0580` | Mathematics | الرياضيات |
| `0620` | Chemistry | الكيمياء |
| `0610` | Biology | الأحياء |
| `0500` | English First Language | اللغة الإنجليزية الأولى |
| `0478` | Computer Science | علوم الحاسب |
| `0455` | Economics | الاقتصاد |
| `0680` | Environmental Management | الإدارة البيئية |
| `0510` | English Second Language | اللغة الإنجليزية الثانية |
| `0417` | ICT | تقنية المعلومات |
| `0471` | Travel and Tourism | السفر والسياحة |
| `0450` | Business Studies | دراسات الأعمال |

---

## 🛠️ التشغيل المحلي · Local run

```bash
git clone https://github.com/Sudafox/CIE-PACK.git
cd CIE-PACK
pip install pymupdf
python server.py
```

ثم افتح · Then open: http://127.0.0.1:8765/

### مكونات المشروع · Project layout

```text
CIE-PACK/
├── static/index.html            # الواجهة العربية/الإنجليزية
├── server.py                    # الخادم المحلي والربط
├── cambridge_question_pack.py   # التحميل والتحقق والقص وبناء PDF
├── run.ps1                      # مشغل ويندوز
├── run.sh                       # مشغل ماك/لينكس
└── docs/assets/                 # صور الشرح
```

---

## ❓ أسئلة شائعة · FAQ

**ليه فبراير–مارس مش ظاهر؟**
لأنه غير متاح لهذه المادة في هذه السنة على المواقع التي يفحصها البرنامج. جرّب سنة أو مادة أخرى.

**ليه خيار جزء من سؤال مختفي؟**
لأن الورقة أو السؤال المختار لا يحتوي على أجزاء أصلًا، مثل أوراق الاختيار من متعدد.

**أول تحقق بياخد وقت ليه؟**
لأن البرنامج يفحص مواقع الأوراق السابقة ويبني فهرس المتاح. بعد ذلك يستخدم النتيجة المحفوظة والأوراق المحملة، فيكون أسرع.

**الملف النهائي شكله إيه؟**
`CIE_PACK.zip` يحتوي على PDF أسئلة واحد مجمع، وPDF إجابات واحد إذا اخترته.

---

## ⚖️ ملحوظة حقوق · Copyright note

Cambridge past papers and mark schemes belong to Cambridge Assessment International Education. This tool is for personal and educational preparation; check your right to redistribute any generated files.

أوراق كامبردج ونماذج إجاباتها ملك لجهة كامبردج للتقييم الدولي. هذه الأداة للإعداد الشخصي والتعليمي؛ تأكد من حقك في إعادة توزيع أي ملفات تنتجها.

---

<p align="center">
  <b>CIE PACK</b> · صُنع للأساتذة · Made for teachers
</p>
