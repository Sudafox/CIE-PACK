# CIE PACK

واجهة عربية/إنجليزية للأساتذة لبناء امتحان مجمع من أسئلة Cambridge IGCSE: اختيار المادة، السنة، الموسم، الورقة، ثم الأسئلة أو أجزائها، وإنتاج PDF للأسئلة وPDF منفصل لنموذج الإجابة.

A bilingual Arabic/English interface for teachers to build a combined Cambridge IGCSE exam: choose subject, year, season, paper, then questions or parts, and produce a questions PDF plus a separate mark-scheme PDF.

## التشغيل بأمر واحد / One-command run

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/Sudafox/CIE-PACK/main/run.ps1 | iex
```

macOS / Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/Sudafox/CIE-PACK/main/run.sh | bash
```


## التشغيل المحلي / Local run

```bash
pip install pymupdf
python server.py
```

ثم افتح http://127.0.0.1:8765/

## المكونات / Components

- `static/index.html` — الواجهة العربية/الإنجليزية
- `cambridge_question_pack.py` — برنامج البايثون الأصلي: تحميل الأوراق، التحقق منها، قص الأسئلة، وبناء PDF
- `server.py` — خادم محلي يربط الواجهة بالبرنامج
- `run.ps1` / `run.sh` — مشغلات الأمر الواحد

## المواسم / Seasons

- May/June — مايو–يونيو (M/J)
- October/November — أكتوبر–نوفمبر (O/N)
- February/March — فبراير–مارس (F/M): يظهر حسب المادة والسنة والمصدر، وليس متاحًا دائمًا

## ملحوظة حقوق / Copyright note

Cambridge past papers and mark schemes belong to Cambridge Assessment International Education. This tool is for personal/educational preparation; check your right to redistribute any generated files.
