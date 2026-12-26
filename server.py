#!/usr/bin/env python3
"""CIE PACK local server: serves the UI and builds PDFs via cambridge_question_pack.py."""
import json, subprocess, sys, zipfile, io, os, webbrowser, threading, traceback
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
        if self.path.startswith("/api/preview"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                subject = q["subject"][0]; paper = q["paper"][0]
                session = q["session"][0]; year = int(q["year"][0]); qnum = int(q["question"][0])
                sys.path.insert(0, str(ROOT))
                import cambridge_question_pack as cqp
                cache = cqp.default_cache_dir(); avail = cqp.Availability(cache)
                info = cqp.read_paper(subject, paper, session, year, cache, avail, progress=False)
                starts = info["starts"]
                idx = next(i for i, s in enumerate(starts) if s["q"] == qnum)
                start = starts[idx]
                doc = info["doc"]; page = doc[start["page"]]
                y0 = max(0, start["y"] - 8)
                if idx + 1 < len(starts) and starts[idx+1]["page"] == start["page"]:
                    y1 = starts[idx+1]["y"] - 4
                else:
                    y1 = page.rect.height - 36
                # Crop to the printed body: exclude the examiner margin
                # strip on the right and the copyright/year footer.
                x1 = page.rect.width
                for strip in cqp.margin_strips(page):
                    if strip.x0 > page.rect.width * 0.6:
                        x1 = min(x1, strip.x0 - 4)
                foot = cqp.footer_line(page)
                if foot:
                    y1 = min(y1, foot[0] - 6)
                clip = cqp.pymupdf.Rect(0, y0, x1, y1)
                pix = page.get_pixmap(clip=clip, dpi=170)
                body = pix.tobytes("png")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            except Exception as e:
                traceback.print_exc(); self.send_json({"error": e.report() if hasattr(e, "report") else f"{e.__class__.__name__}: {e}"}, 400)
            return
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
                    self.send_json({"subject": subject, "year": year, "session": session, "papers": papers, "engineVersion": cqp.VERSION})
                else:
                    years = avail.years(subject)
                    entry = avail.entry(subject)
                    data = {}
                    for y in years:
                        have = entry.get("years", {}).get(str(y), {})
                        data[str(y)] = [s for s in ("F/M", "M/J", "O/N") if have.get(s)]
                    self.send_json({"subject": subject, "years": years, "sessionsByYear": data, "engineVersion": cqp.VERSION})
            except Exception as e:
                traceback.print_exc(); self.send_json({"error": e.report() if hasattr(e, "report") else f"{e.__class__.__name__}: {e}"}, 400)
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
                note = cqp.syllabus_note(subject, [year])
                self.send_json({
                    "subject": subject, "paper": paper, "session": session, "year": year,
                    "title": info.get("title"), "questions": info.get("available") or [],
                    "total": len(info.get("available") or []),
                    "parts": parts, "subs": subs,
                    "hasParts": bool(parts),
                    "noWhole": info.get("no_whole") or [],
                    "blocked": [[q, part] for q, part in (info.get("blocked") or [])],
                    "engineVersion": cqp.VERSION,
                    "syllabusChangeYear": note[0] if note else None,
                })
            except Exception as e:
                traceback.print_exc(); self.send_json({"error": e.report() if hasattr(e, "report") else f"{e.__class__.__name__}: {e}"}, 400)
            return
        if self.path in ("/", ""):
            self.path = "/index.html"
        return super().do_GET()
    def do_POST(self):
        if self.path == "/api/update":
            try:
                out = subprocess.run(["git", "-C", str(ROOT), "pull", "--ff-only"],
                                     capture_output=True, text=True, timeout=120)
                self.send_json({"ok": out.returncode == 0,
                                "output": (out.stdout + out.stderr).strip()})
                if out.returncode == 0:
                    def restart():
                        # Start the new server after this one exits so the
                        # port is free (execv keeps the listening socket on
                        # Windows and the new process cannot bind).
                        subprocess.Popen(
                            [sys.executable, "-c",
                             "import time,subprocess,sys;time.sleep(1.5);"
                             "subprocess.Popen([sys.executable, sys.argv[1]])",
                             str(ROOT / "server.py")],
                            cwd=str(ROOT))
                        os._exit(0)
                    threading.Timer(0.5, restart).start()
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return
        if self.path != "/api/build":
            self.send_error(404); return
        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            selections = data.get("selections") or data.get("items") or []
            if not selections:
                raise ValueError("No selections received / لم يتم استلام اختيارات")
            sys.path.insert(0, str(ROOT))
            import cambridge_question_pack as cqp
            specs = []
            where = {}
            for index, s in enumerate(selections, 1):
                subject = str(s.get("subjectCode") or s.get("subject") or "")
                session = str(s.get("session") or "")
                year = int(s.get("year") or 0)
                paper = str(s.get("paper") or "")
                qtext = str(s.get("question") or s.get("label") or "").replace("Q", "").strip()
                if not subject or not session or not year or not paper or not qtext:
                    raise ValueError(f"Incomplete selection: {s}")
                parsed = cqp.parse_selection(qtext)
                tag = cqp.paper_tag(subject, paper, session, year)
                if tag not in where:
                    where[tag] = dict(subject=subject, paper=paper, session=session,
                                      year=year, questions=[], renumber={}, order={}, labels={})
                    specs.append(where[tag])
                spec = where[tag]
                for item in parsed:
                    if item not in spec["questions"]:
                        spec["questions"].append(item)
                    spec["order"][item] = index
                    spec["renumber"][item[0]] = index
                    spec["labels"][item] = "Question %d" % index
            specs.sort(key=lambda sp: min(sp["order"].values()))
            for sp in specs:
                sp["questions"].sort(key=lambda item: sp["order"][item])
            for old in OUTPUT.glob("*.pdf"):
                old.unlink()
            questions_pdf, ms_pdf = cqp.build(specs, OUTPUT)
            pdfs = [Path(questions_pdf)]
            if data.get("includeAnswers", True) and ms_pdf:
                pdfs.append(Path(ms_pdf))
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
