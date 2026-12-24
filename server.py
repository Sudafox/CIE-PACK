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
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path.startswith("/api/availability") or self.path.startswith("/api/papers"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                subject = q["subject"][0]
                sys.path.insert(0, str(ROOT))
                import cambridge_question_pack as cqp
                cache = cqp.default_cache_dir()
                avail = cqp.Availability(cache)
                if self.path.startswith("/api/papers"):
                    year = int(q["year"][0]); session = q["session"][0]
                    papers = avail.papers(subject, year, session)
                    self.send_json({"subject": subject, "year": year, "session": session, "papers": papers})
                else:
                    years = avail.years(subject)
                    entry = avail.entry(subject)
                    data = {}
                    for y in years:
                        have = entry.get("years", {}).get(str(y), {})
                        data[str(y)] = [s for s in ("F/M", "M/J", "O/N") if have.get(s)]
                    self.send_json({"subject": subject, "years": years, "sessionsByYear": data})
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            return
        if self.path.startswith("/api/paper"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                subject = q["subject"][0]; paper = q["paper"][0]
                session = q["session"][0]; year = int(q["year"][0])
                sys.path.insert(0, str(ROOT))
                import cambridge_question_pack as cqp
                cache = cqp.default_cache_dir()
                avail = cqp.Availability(cache)
                info = cqp.read_paper(subject, paper, session, year, cache, avail, progress=False)
                parts_ok = cqp.parts_with_answers(info, cache, avail)
                parts = {}
                for qq, labels in (parts_ok or {}).items():
                    parts[str(qq)] = [item[0] for item in labels]
                subs = {}
                for qq, per in (info.get("subs_ok") or {}).items():
                    subs[str(qq)] = {letter: [item[0] for item in found] for letter, found in per.items()}
                self.send_json({
                    "subject": subject, "paper": paper, "session": session, "year": year,
                    "title": info.get("title"), "questions": info.get("available") or [],
                    "total": len(info.get("available") or []),
                    "parts": parts, "subs": subs,
                    "hasParts": bool(parts),
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 400)
            return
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
