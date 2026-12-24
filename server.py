#!/usr/bin/env python3
"""CIE PACK local server: serves the UI and builds PDFs via cambridge_question_pack.py."""
import json, subprocess, sys, zipfile, io, os, webbrowser, threading
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
OUTPUT = ROOT / "output"
OUTPUT.mkdir(exist_ok=True)

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(STATIC), **kw)
    def do_GET(self):
        if self.path in ("/", ""):
            self.path = "/index.html"
        return super().do_GET()
    def do_POST(self):
        if self.path != "/api/build":
            self.send_error(404); return
        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            selections = data.get("selections") or data.get("items") or []
            if not selections:
                raise ValueError("No selections received / لم يتم استلام اختيارات")
            groups = defaultdict(list)
            for s in selections:
                key = (str(s.get("subjectCode") or s.get("subject") or ""),
                       str(s.get("session") or ""), str(s.get("year") or ""),
                       str(s.get("paper") or ""))
                q = str(s.get("question") or s.get("label") or "").replace("Q", "").strip()
                if not all(key) or not q:
                    raise ValueError(f"Incomplete selection: {s}")
                groups[key].append(q)
            produced = []
            for (subject, session, year, paper), questions in groups.items():
                cmd = [sys.executable, str(ROOT / "cambridge_question_pack.py"),
                       "--subject", subject, "--paper", paper,
                       "--session", session, "--year", year,
                       "--questions", ",".join(questions),
                       "--outdir", str(OUTPUT)]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                if result.returncode != 0:
                    raise RuntimeError(result.stdout + "\n" + result.stderr)
            pdfs = sorted(OUTPUT.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not pdfs:
                raise RuntimeError("No PDF was produced / لم يتم إنتاج ملف PDF")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for p in pdfs[:20]:
                    z.write(p, p.name)
            body = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="CIE_PACK.zip"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        except Exception as e:
            body = json.dumps({"error": str(e)}, ensure_ascii=False).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    url = f"http://127.0.0.1:{port}/"
    print(f"CIE PACK running at {url}  (Ctrl+C to stop)")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
