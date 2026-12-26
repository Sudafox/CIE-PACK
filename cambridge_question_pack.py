#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cambridge_question_pack.py

Build a "questions only" PDF (plus a matching mark-scheme PDF) from a Cambridge
IGCSE past paper.

It downloads the question paper and the mark scheme from a handful of free
past-paper sites, finds where each requested question really starts and ends
by reading the PDF's text and layout, cuts those regions out, and puts them
together with a grey header band on every page and an index page at the front.

A download is only used after it has been checked: it has to be a complete
PDF, and its cover has to name the same subject code, paper, session and year
that was asked for, with at least the number of pages that cover claims.  A
site that is down, behind, or serving the wrong file is passed over and the
next one is tried, so a question is never cut out of the wrong paper.

Usage (interactive - pick from menus):
    python cambridge_question_pack.py

The menus list only what those sites actually have: pick a subject, then
a paper, then the questions.  Every menu has "b) Back" and "q) Quit", and
after each set of questions you can add more from the same paper or start
another one; everything chosen ends up in the same two PDFs.

A question can be taken whole or, where the paper splits it cleanly, one part
at a time: 2a is part (a) of question 2, and it brings its (i), (ii) sub-parts
and their mark-scheme rows with it.

The questions PDF is A4: questions follow one another down the page with a
blank line between them, and start a new page when the next one does not fit.

Usage (all arguments on one line):
    python cambridge_question_pack.py --subject 0625 --paper 11 --session M/J --year 2020 --questions 1-5

Several papers in one PDF:
    python cambridge_question_pack.py --subject 0625 --paper 11 --paper 31 --questions 1-5 --questions 1,2

Downloaded papers are kept in one folder (CambridgePapers in his home folder,
or the papers folder beside this script if there already is one) and reused,
so a paper he already pulled is never downloaded twice. --cache-info shows the
folder and how much space it takes, --clear-cache empties it, and the subject
menu has an entry for the same thing.

What the sites have (subjects, years, sessions, papers) is cached in
pastpapers_index.json inside that folder, so the menus open instantly after
the first run; it is rechecked once a week and whenever a new exam year may
exist.

Requires: pip install pymupdf
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

try:
    import pymupdf
except ImportError:  # older PyMuPDF releases only expose the "fitz" name
    try:
        import fitz as pymupdf
    except ImportError:
        sys.exit(
            "PyMuPDF is not installed.\n"
            "Run this first:  pip install pymupdf"
        )


# --------------------------------------------------------------------------
# Subjects and sessions
#
# To add a subject, add one line: the code, then the subject name exactly as
# the sites spell it in their folders (<name>-<code>). Everything here is an
# IGCSE subject. For another level give a pair instead:
#     "9702": ("Physics", "AS-A-Level"),
# --------------------------------------------------------------------------
DEFAULT_LEVEL = "IGCSE"

# Bumped whenever the script changes, so an old copy is obvious at a glance.
VERSION = "6.12"
VERSION_DATE = "25 December 2026"

SUBJECTS = {
    "0625": "Physics",
    "0580": "Mathematics",
    "0620": "Chemistry",
    "0610": "Biology",
    "0500": "English First Language",
    "0478": "Computer Science",
    "0455": "Economics",
    "0680": "Environmental Management",
    "0510": "English Second Language oral endorsement",
    "0417": "Information and Communication Technology",
    "0471": "Travel and Tourism",
    "0450": "Business Studies",
}

# ---------------------------------------------------------------- syllabus
# The year each subject's syllabus last moved in a way that changes questions:
# a new paper structure, different marks or durations, or topics added and
# removed.  A paper from an earlier year still cuts and prints, but its
# questions may not belong to the syllabus in force now, so the window says so
# once instead of refusing the paper.
SYLLABUS_CHANGE = {
    "0625": (2023, "2023 syllabus: topic structure rewritten, space physics added"),
    "0610": (2023, "2023 syllabus: topic structure rewritten"),
    "0620": (2023, "2023 syllabus: topic structure rewritten"),
    "0417": (2023, "2023 syllabus: marks and duration cut, Papers 2 and 3 renamed"),
    "0471": (2024, "2024 syllabus: coursework removed, content restructured"),
    "0510": (2024, "2024 syllabus: tiering removed, Listening all multiple choice"),
    "0450": (2023, "2023 revision; the code becomes 0264 from March 2027"),
    "0455": (2023, "2023 revision; a larger change follows in 2027"),
    "0452": (2023, "2023 revision; a larger change follows in 2027"),
    "0478": (2023, "2023 revision; Python only from 2026"),
    "0500": (2024, "2024 syllabus: Paper 1 restructured"),
    "0580": (2025, "2025 syllabus: a non-calculator paper in each tier"),
    "0680": (2025, "2025 syllabus: papers renamed, content restructured"),
}


def syllabus_note(subject, years):
    """
    (changed_year, note, oldest_chosen) when chosen years predate the change.

    None when the subject has no table entry, or every chosen year is on the
    syllabus in force now.  The window only warns: the paper is still cut.
    """
    entry = SYLLABUS_CHANGE.get(subject)
    if not entry:
        return None
    try:
        old = [int(y) for y in years if int(y) < entry[0]]
    except (TypeError, ValueError):
        return None
    if not old:
        return None
    return (entry[0], entry[1], min(old))


# session code -> (letter used in the file name, folder suffix, label)
SESSIONS = {
    "M/J": ("s", "May-June", "May/June"),
    "O/N": ("w", "Oct-Nov", "October/November"),
    "F/M": ("m", "Feb-March", "February/March"),
}

# Layout constants
H_FIRST = 46.0          # height of the header band on the first page of a block
H_CONT = 24.0           # height of the header band on continuation pages
BAND_FILL = (0.92, 0.92, 0.92)
TOP_LIMIT = 45.0        # everything above this on a page is page furniture
GAP = 8.0               # blank space kept above the next question's number
MIN_TAIL = 70.0         # less than this above the next question stays with it


# --------------------------------------------------------------------------
# Input handling
# --------------------------------------------------------------------------
def parse_questions(text):
    """'1-5' / '1,2' / '1-3, 5' / '1 2 3' -> [1, 2, 3, 4, 5]"""
    text = (text or "").strip()
    if not text:
        raise ValueError("No question numbers given.")
    out = []
    for part in re.split(r"[,;\s]+", text):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            out.extend(range(a, b + 1))
        elif re.fullmatch(r"\d+", part):
            out.append(int(part))
        else:
            raise ValueError(
                "'%s' is not a question number. Use e.g. 1-5 or 1,2,3" % part
            )
    seen, result = set(), []
    for q in out:
        if q not in seen:
            seen.add(q)
            result.append(q)
    return result


PART_TOKEN = re.compile(r"^(\d{1,2})\s*\(?\s*([a-z])\s*\)?$")
SUB_TOKEN = re.compile(
    r"^(\d{1,2})\s*\(?\s*([a-z])\s*\)?\s*[.\u00b7]?\s*\(?\s*"
    r"(i{1,3}|iv|v|vi{1,3}|ix|x)\s*\)?$")
SUB_RANGE = re.compile(
    r"^(\d{1,2})\s*\(?\s*([a-z])\s*\)?\s*[.\u00b7]?\s*\(?\s*"
    r"(i{1,3}|iv|v|vi{1,3}|ix|x)\s*\)?\s*-\s*\(?\s*"
    r"(i{1,3}|iv|v|vi{1,3}|ix|x)\s*\)?$")


def parse_selection(text, parts=None, subs=None):
    """
    '1-3, 2a, 4(b)' -> [(1, None), (2, None), (3, None), (2, 'a'), (4, 'b')]
    '2a.i, 2a.iii' -> [(2, 'a(i)'), (2, 'a(iii)')]

    A bare number is a whole question, a number with a letter is one part of
    it, and a letter with a roman numeral is one sub-part of that part.  parts
    maps a question to the part letters it has and subs maps a question to
    {letter: [romans]}; when they are given, anything not in them is refused
    rather than guessed at.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("No question numbers given.")
    out = []
    for piece in re.split(r"[,;\s]+", text):
        if not piece:
            continue
        whole = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", piece)
        sub_range = SUB_RANGE.match(piece)
        part = PART_TOKEN.match(piece)
        sub = SUB_TOKEN.match(piece)
        if whole:
            a, b = int(whole.group(1)), int(whole.group(2))
            if a > b:
                a, b = b, a
            out.extend((q, None) for q in range(a, b + 1))
        elif sub_range:
            q, letter = int(sub_range.group(1)), sub_range.group(2)
            first, last = sub_range.group(3), sub_range.group(4)
            if first not in ROMANS or last not in ROMANS:
                raise ValueError("'%s' is not a sub-part range." % piece)
            i, j = ROMANS.index(first), ROMANS.index(last)
            if i > j:
                i, j = j, i
            out.extend((q, "%s(%s)" % (letter, roman)) for roman in ROMANS[i:j + 1])
        elif sub:
            out.append((int(sub.group(1)), "%s(%s)" % (sub.group(2), sub.group(3))))
        elif part:
            out.append((int(part.group(1)), part.group(2)))
        elif re.fullmatch(r"\d{1,2}", piece):
            out.append((int(piece), None))
        else:
            raise ValueError(
                "'%s' is not a question, part or sub-part. Use e.g. 1-5, 2a, "
                "3(b) or 2a.iii" % piece)
    if parts is not None:
        for q, part in out:
            if part is None:
                continue
            letter, roman = split_part(part)
            if q not in parts:
                raise ValueError("Question %d is not split into parts." % q)
            if letter not in parts[q]:
                raise ValueError("Question %d has no part (%s)." % (q, letter))
            if roman:
                allowed = (subs or {}).get(q, {}).get(letter) or []
                if roman not in allowed:
                    if allowed:
                        raise ValueError(
                            "Question %d part (%s) has sub-parts %s, not (%s)."
                            % (q, letter, ", ".join("(%s)" % r for r in allowed), roman))
                    raise ValueError(
                        "Question %d part (%s) is not split into sub-parts."
                        % (q, letter))
    seen, result = set(), []
    for item in out:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def format_selection(items):
    """[(1,None),(2,None),(3,None),(2,'a')] -> '1-3, 2a'"""
    wholes = sorted(q for q, part in items if part is None)
    parts = sorted((q, part) for q, part in items if part is not None)
    pieces = []
    run = []
    for q in wholes:
        if run and q == run[-1] + 1:
            run.append(q)
            continue
        if run:
            pieces.append(str(run[0]) if len(run) == 1 else "%d-%d" % (run[0], run[-1]))
        run = [q]
    if run:
        pieces.append(str(run[0]) if len(run) == 1 else "%d-%d" % (run[0], run[-1]))
    pieces.extend("%d%s" % (q, part) for q, part in parts)
    return ", ".join(pieces) if pieces else "none"


ROMANS = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x")
SUB_LABEL = re.compile(r"^\((i|ii|iii|iv|v|vi|vii|viii|ix|x)\)$")
PART_WITH_SUB = re.compile(r"^([a-z])(?:\((i|ii|iii|iv|v|vi|vii|viii|ix|x)\))?$")


def split_part(part):
    """'a' -> ('a', None); 'a(iii)' -> ('a', 'iii')."""
    match = PART_WITH_SUB.match(part or "")
    if not match:
        return part, None
    return match.group(1), match.group(2)


def part_display(part):
    """'a' -> '(a)'; 'a(iii)' -> '(a)(iii)'."""
    letter, sub = split_part(part)
    return "(%s)" % letter + ("(%s)" % sub if sub else "")


def ms_prefix(q, part):
    """How the mark scheme writes a selection: '2(a)', '2(a)(iii)'."""
    return "%d%s" % (q, part_display(part))


def selection_label(q, part=None):
    """Q2, Q2(a) or Q2(a)(iii)."""
    return "Q%d%s" % (q, part_display(part)) if part else "Q%d" % q


def ms_row_range(rows, q, part):
    """First and last mark-scheme row that belong to one selection."""
    if part is None:
        indexes = [i for i, row in enumerate(rows) if row["q"] == q]
    else:
        prefix = ms_prefix(q, part)
        indexes = [i for i, row in enumerate(rows)
                   if (row.get("label") or "").startswith(prefix)]
    return (indexes[0], indexes[-1]) if indexes else None


def normalise_session(text):
    t = (text or "").strip().upper().replace(" ", "")
    aliases = {
        "M/J": "M/J", "MJ": "M/J", "MAY/JUNE": "M/J", "MAYJUNE": "M/J",
        "JUNE": "M/J", "SUMMER": "M/J",
        "O/N": "O/N", "ON": "O/N", "OCT/NOV": "O/N", "OCTNOV": "O/N",
        "OCTOBER/NOVEMBER": "O/N", "NOVEMBER": "O/N", "WINTER": "O/N",
        "F/M": "F/M", "FM": "F/M", "FEB/MARCH": "F/M", "FEBMARCH": "F/M",
    }
    if t in aliases:
        return aliases[t]
    raise ValueError("Unknown session '%s'. Use M/J (May/June), O/N (Oct/Nov) or F/M (Feb/March)." % text)


def normalise_year(text):
    t = (text or "").strip()
    if not re.fullmatch(r"\d{2}|\d{4}", t):
        raise ValueError("Unknown year '%s'. Use four digits, e.g. 2020." % text)
    year = int(t)
    if year < 100:
        year += 2000
    if not (1990 <= year <= 2100):
        raise ValueError("Year %s looks wrong." % text)
    return year


# --------------------------------------------------------------------------
# Menus
# --------------------------------------------------------------------------
class Back(Exception):
    """Go up one menu."""


class Quit(Exception):
    """Leave without building anything."""


# --------------------------------------------------------------------------
# Colour
#
# Colour is a layer over the layout, never the thing that carries the meaning:
# every line reads the same with it switched off.  It marks the current step,
# the choice already made, a warning, an error and success - nothing else, and
# never a list or a paragraph.  A Windows console has to have ANSI handling
# switched on first; a console that will not take it, a redirected file, or
# NO_COLOR in the environment all get plain text.
# --------------------------------------------------------------------------
COLOURS = {
    "title": "1;36",     # bold cyan  - the banner
    "step": "36",        # cyan       - the menu you are looking at
    "chosen": "32",      # green      - what is set
    "warn": "33",        # yellow     - worth knowing, not fatal
    "error": "31",       # red        - it did not work
    "ok": "1;32",        # bold green - it worked
    "dim": "90",         # grey       - detail that is not the point
    "prompt": "33",      # yellow     - the line waiting for his answer
}

# The subject list is the one place that gets a colour per line, so it can be
# scanned rather than read: bright, bold, and all of them legible on black.
# Seven is enough to keep neighbours apart; a longer list cycles rather than
# inventing shades that turn muddy on a console.
SUBJECT_COLOURS = ("1;93",    # bright yellow
                   "1;92",    # bright green
                   "1;96",    # bright cyan
                   "1;95",    # bright magenta
                   "1;97",    # bright white
                   "1;94",    # bright blue
                   "1;91")    # bright red

_COLOUR = None
TRAIL = ""               # "where you are" line, printed above each menu


def _windows_ansi():
    """Switch ANSI escapes on for this console; False if it will not take them."""
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)          # STDOUT
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable = 0x0004                              # VIRTUAL_TERMINAL_PROCESSING
        if mode.value & enable:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable))
    except Exception:
        return False


def use_colour():
    """Whether this run may colour its output.  Worked out once."""
    global _COLOUR
    if _COLOUR is not None:
        return _COLOUR
    _COLOUR = False
    try:
        if os.environ.get("NO_COLOR"):
            return _COLOUR
        if (os.environ.get("TERM") or "").lower() == "dumb":
            return _COLOUR
        if not sys.stdout.isatty():
            return _COLOUR
        _COLOUR = _windows_ansi() if os.name == "nt" else True
    except Exception:
        _COLOUR = False
    return _COLOUR


def paint_code(text, code):
    """`text` in a raw ANSI colour code, or exactly as it is when colour is off."""
    if not code or not use_colour():
        return text
    return "\033[%sm%s\033[0m" % (code, text)


def paint(text, style):
    """`text` in one of COLOURS, or exactly as it is when colour is off."""
    return paint_code(text, COLOURS.get(style))


def subject_colour(index):
    """The colour for the index-th subject, cycling when there are more."""
    return SUBJECT_COLOURS[index % len(SUBJECT_COLOURS)]


def set_trail(text):
    """Remember the line that shows where in the flow the next menu sits."""
    global TRAIL
    TRAIL = text or ""


def choose(heading, options, prompt="Choose", default=None, back=True,
           quit_=True, back_label="Back", range_hint=None):
    """
    Show a numbered menu and return the key of the chosen line.

    options is a list of (key, label).  Typing b raises Back, q raises Quit.
    `default` is a key that Enter accepts without typing anything.
    """
    print()
    if TRAIL:
        print(paint("  " + TRAIL, "dim"))
    print(paint(heading, "step"))
    for number, (key, label) in enumerate(options, 1):
        print("  %2d) %s" % (number, label))
    if back:
        print("   b) %s" % back_label)
    if quit_:
        print("   q) Quit")

    lookup = {}
    default_number = None
    for number, (key, label) in enumerate(options, 1):
        lookup[str(number)] = key
        if default is not None and key == default:
            default_number = number
    # The prompt says what he may type.  Enter still takes the default, which
    # is spelled out in the heading where it matters, not here.
    ask = "%s [%s]: " % (prompt, range_hint or "1-%d" % len(options))

    while True:
        try:
            raw = input(paint(ask, "prompt")).strip()
        except EOFError:
            raise Quit()
        low = raw.lower()
        if not raw:
            if default_number:
                return lookup[str(default_number)]
            print(paint("  Type a number from the list.", "warn"))
            continue
        if low in ("b", "back") and back:
            raise Back()
        if low in ("q", "quit", "exit"):
            raise Quit()
        if raw in lookup:
            return lookup[raw]
        allowed = "a number, b or q" if back else "a number or q"
        print(paint("  %s is not on the list. Type %s." % (raw, allowed), "warn"))


def format_ranges(numbers):
    """[1,2,3,5] -> '1-3, 5'"""
    numbers = sorted(numbers)
    if not numbers:
        return "none"
    parts = []
    start = previous = numbers[0]
    for q in numbers[1:]:
        if q == previous + 1:
            previous = q
            continue
        parts.append(str(start) if start == previous else "%d-%d" % (start, previous))
        start = previous = q
    parts.append(str(start) if start == previous else "%d-%d" % (start, previous))
    return ", ".join(parts)


def script_line_count():
    """How long this file is - the quickest way to tell two copies apart."""
    try:
        return len(Path(__file__).resolve().read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        return None


def version_text():
    lines = script_line_count()
    return "cambridge_question_pack.py  v%s (%s)%s  -  %d sites: %s" % (
        VERSION, VERSION_DATE, ", %d lines" % lines if lines else "",
        len(SOURCES), ", ".join(source.name for source in SOURCES))


def console_safe(text):
    """Windows consoles cannot always print every character a title may hold."""
    if not text:
        return text
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return text.encode("ascii", "replace").decode("ascii")


def subject_label(code):
    entry = SUBJECTS[code]
    name = entry if isinstance(entry, str) else entry[0]
    return "%s  %s" % (code, name)


# --------------------------------------------------------------------------
# What the sites actually have
#
# The menus must never offer a paper that is not there, so availability is
# found by asking each site for the file itself (a HEAD request: a few
# milliseconds each) and then cached in pastpapers_index.json in the paper
# folder.
# A cached answer is reused for a week, and always rechecked once a new exam
# year could have been published.
# --------------------------------------------------------------------------
CANDIDATE_PAPERS = ["11", "12", "13", "21", "22", "23", "31", "32", "33",
                    "41", "42", "43", "51", "52", "53", "61", "62", "63"]
# Cheapest paper to try first when only "does this year/session exist" matters.
SENTINELS = ["11", "12", "21", "22", "13", "31", "32", "41", "51", "61",
             "23", "33", "62", "42", "43", "52", "53", "63"]
OLDEST_YEAR = 2010
INDEX_NAME = "pastpapers_index.json"
INDEX_MAX_AGE_DAYS = 3
PROBE_WORKERS = 12
PROBE_TIMEOUT = 30


def probe(url, headers=None):
    """'yes' if the file is there, 'no' if it is not, 'err' if we cannot tell."""
    sent = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) cambridge-question-pack/2.0",
        "Accept": "application/pdf,*/*",
    }
    sent.update(headers or {})
    request = urllib.request.Request(url, method="HEAD", headers=sent)
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
            content_type = (response.headers.get("Content-Type") or "").lower()
            if response.status != 200:
                return "err"
            if "pdf" in content_type or "octet-stream" in content_type:
                return "yes"
            if "html" in content_type or content_type.startswith("text/"):
                return "no"        # a web page where a file should be
            return "yes" if not content_type else "err"
    except urllib.error.HTTPError as exc:
        return "no" if exc.code == 404 else "err"
    except Exception:
        return "err"


# --------------------------------------------------------------------------
# The paper folder
# --------------------------------------------------------------------------
# Every downloaded paper is kept here, so a second run uses it instead of
# downloading again.  He asked for that: if it is in the folder, use it.
CACHE_FOLDER = "CambridgePapers"
CACHE_KEY = "__cache__"


def default_cache_dir():
    """
    Where downloaded papers live.

    A papers folder already sitting beside this script is used as it is, so
    nothing he already has is stranded.  Otherwise a folder of his own, with
    the folder beside the script and the temp folder as fallbacks for a
    machine where the home folder is not writable.
    """
    beside = Path(__file__).resolve().parent / "_sources"
    try:
        if beside.is_dir():
            return beside
    except OSError:
        pass
    for candidate in (Path.home() / CACHE_FOLDER,
                      Path(__file__).resolve().parent / CACHE_FOLDER,
                      Path(tempfile.gettempdir()) / CACHE_FOLDER):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    return Path(tempfile.gettempdir()) / CACHE_FOLDER


def plural(count):
    """'1 file', '2 files'."""
    return "" if count == 1 else "s"


def cache_files(folder):
    """The paper files held in the folder."""
    folder = Path(folder)
    try:
        return sorted(path for path in folder.glob("*.pdf") if path.is_file())
    except OSError:
        return []


def cache_usage(folder):
    """(how many papers, how many bytes)."""
    total = 0
    files = cache_files(folder)
    for path in files:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return len(files), total


def human_size(size):
    if size >= 1024 ** 3:
        return "%.1f GB" % (size / float(1024 ** 3))
    if size >= 1024 ** 2:
        return "%.1f MB" % (size / float(1024 ** 2))
    if size >= 1024:
        return "%d KB" % round(size / 1024.0)
    return "%d bytes" % size


def clear_cache(folder):
    """Delete every downloaded paper. Returns (files removed, bytes freed)."""
    removed = freed = 0
    for path in cache_files(folder):
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            continue
        removed += 1
        freed += size
    try:
        for leftover in Path(folder).glob("*.pdf.*"):     # half-done downloads
            leftover.unlink()
    except OSError:
        pass
    return removed, freed


def opens_as_pdf(path):
    """Cheap local check that a cached file is still a usable paper."""
    try:
        doc = pymupdf.open(str(path))
    except Exception:
        return False
    try:
        if doc.needs_pass or doc.page_count < 1:
            return False
        first = doc[0]
        if first.rect.width < 200 or first.rect.height < 200:
            return False
        return bool(first.get_text().strip())
    except Exception:
        return False
    finally:
        doc.close()


def manage_cache(cache):
    """Show what the paper folder holds, and empty it if he asks."""
    count, size = cache_usage(cache)
    print()
    print("  Paper folder: %s" % cache)
    if not count:
        print("  It is empty. Papers are downloaded here once and reused "
              "after that, so this is where they will pile up.")
        return
    print("  %d paper file%s, %s" % (count, plural(count), human_size(size)))
    print("  They are kept so a paper you already pulled is never downloaded "
          "again.")
    try:
        choice = choose("Downloaded papers",
                        [("empty", "Empty the folder - delete all %d file%s"
                          % (count, plural(count)))],
                        prompt="Do")
    except Back:
        return
    if choice != "empty":
        return
    try:
        answer = input(paint("  Delete all %d paper file%s? This cannot be undone "
                             "[y/N]: " % (count, plural(count)), "prompt")).strip().lower()
    except EOFError:
        raise Quit()
    if answer not in ("y", "yes"):
        print(paint("  Nothing was deleted.", "warn"))
        return
    removed, freed = clear_cache(cache)
    print("  Deleted %d file%s, freed %s."
          % (removed, plural(removed), human_size(freed)))
    print("  The list of what the sites have is kept, so the menus stay quick.")


class Availability:
    """What the past-paper sites have, and what we already hold from them."""

    def __init__(self, cache_dir, say=None):
        self.cache_dir = Path(cache_dir)
        self.path = self.cache_dir / INDEX_NAME
        self.say = say or (lambda text: None)
        self.data = {"version": 3, "subjects": {}, "last": {}, "files": {}}
        self.unchecked = 0
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("version") == 3:
                self.data = loaded
        except (OSError, ValueError):
            pass
        self.data.setdefault("subjects", {})
        self.data.setdefault("last", {})
        self.data.setdefault("files", {})

    # ---------------- cache file ----------------
    def save(self):
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")
        except OSError:
            pass        # a read-only folder must not stop the run

    def entry(self, subject):
        return self.data["subjects"].setdefault(
            subject, {"checked": "", "years": {}, "papers": {}, "titles": {}})

    def fresh(self, subject):
        entry = self.data["subjects"].get(subject)
        if not entry or not entry.get("checked"):
            return False
        try:
            checked = datetime.fromisoformat(entry["checked"])
        except ValueError:
            return False
        if datetime.now() - checked > timedelta(days=INDEX_MAX_AGE_DAYS):
            return False
        years = [int(y) for y in entry.get("years", {})]
        if years and max(years) < datetime.now().year - 1:
            return False        # a new exam year may have appeared since
        return True

    # ---------------- discovery ----------------
    def years(self, subject):
        """[2010, 2011, ...] - newest last."""
        if not self.fresh(subject):
            self.discover(subject)
        elif self.current_year_appeared(subject):
            self.discover(subject)
        entry = self.entry(subject)
        return sorted(int(y) for y in entry["years"])

    def current_year_appeared(self, subject):
        """
        Has a year newer than the cached ones turned up since?

        A cached list must never keep a new exam year hidden, so this asks a
        few cheap questions about the missing years before trusting it.  The
        answer is remembered for the day, so it costs nothing on later runs.
        """
        newest = self.newest(subject)
        current = datetime.now().year
        if not newest or newest[0] >= current:
            return False
        entry = self.entry(subject)
        looked = entry.setdefault("looked_for", {})
        if looked.get(str(current)) == datetime.now().strftime("%Y-%m-%d"):
            return False
        combos = [(year, session)
                  for year in range(newest[0] + 1, current + 1)
                  for session in ("M/J", "O/N", "F/M")]
        found = set()
        for paper in ("11", "12"):
            jobs = [(combo, subject, paper, combo[1], combo[0], DISCOVERY_ORDER)
                    for combo in combos]
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=PROBE_WORKERS) as pool:
                found = self.ask_sites(jobs, pool)
            if found:
                break
        looked[str(current)] = datetime.now().strftime("%Y-%m-%d")
        self.save()
        return bool(found)

    def sessions(self, subject, year):
        """
        Which sessions exist for this year, checking before answering.

        A session that is missing may simply have just come out, so the sites
        are asked about that one combination before he is told it is not
        there.  Only the current exam year can still gain a session, and a no
        is remembered for the day, so this costs one look, not one per run.
        """
        entry = self.entry(subject)
        have = entry["years"].get(str(year), {})
        for session in ("F/M", "M/J", "O/N"):
            if have.get(session) or not self.session_maybe_new(subject, year, session):
                continue
            if self.probe_session(subject, year, session):
                have = entry["years"].setdefault(str(year), {})
                have[session] = True
                self.save()
        return [s for s in ("F/M", "M/J", "O/N") if have.get(s)]

    def session_maybe_new(self, subject, year, session):
        """
        Could this session still turn up?

        A session appears inside its own exam year, so anything older than
        last year is settled: probing there would spend requests on sites he
        depends on for nothing.  This year and last year are worth a look.
        """
        if year < datetime.now().year - 1:
            return False
        missed = self.entry(subject).get("missed", {})
        return missed.get("%d|%s" % (year, session)) != datetime.now().strftime("%Y-%m-%d")

    def probe_session(self, subject, year, session):
        """
        Ask the sites about one subject/year/session right now.

        A paper published this week must not stay hidden behind a cached list,
        so when a session is missing this looks before saying no.  Two short
        rounds: a few of the cheapest paper codes on the two biggest archives
        first, then the next few codes if that came back empty.
        """
        if year >= datetime.now().year:
            self.say("Checking whether %s %s %d is out yet ..."
                     % (subject_label(subject), SESSIONS[session][2], year))
        else:
            self.say("Checking the past-paper sites for %s %s %d ..."
                     % (subject_label(subject), SESSIONS[session][2], year))
        rounds = (SENTINELS[:4], SENTINELS[4:10])
        found = False
        for codes in rounds:
            jobs = [(paper, subject, paper, session, year, DISCOVERY_ORDER[:2])
                    for paper in codes]
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=PROBE_WORKERS) as pool:
                if self.ask_sites(jobs, pool):
                    found = True
                    break
        entry = self.entry(subject)
        if found:
            entry.setdefault("years", {}).setdefault(str(year), {})[session] = True
            entry.setdefault("papers", {}).pop("%d|%s" % (year, session), None)
            entry.get("missed", {}).pop("%d|%s" % (year, session), None)
            self.save()
            return True
        entry.setdefault("missed", {})["%d|%s" % (year, session)] = \
            datetime.now().strftime("%Y-%m-%d")
        self.save()
        return False

    def newest(self, subject):
        """(year, session) of the newest paper any site has, or None."""
        entry = self.entry(subject)
        years = sorted(int(y) for y in entry["years"])
        if not years:
            return None
        year = years[-1]
        have = entry["years"][str(year)]
        sessions = [s for s in ("F/M", "M/J", "O/N") if have.get(s)]
        return year, (sessions[-1] if sessions else "M/J")

    def papers(self, subject, year, session):
        """Every paper code any site has for this subject/year/session."""
        entry = self.entry(subject)
        key = "%d|%s" % (year, session)
        cached = entry["papers"].get(key)
        if cached is not None:
            return list(cached)
        self.say("Checking which papers exist for %s %s %d ..."
                 % (subject_label(subject), SESSIONS[session][2], year))
        found = self.scan_papers(subject, year, session)
        entry["papers"][key] = found
        self.save()
        return list(found)

    def ask_sites(self, jobs, pool):
        """
        Probe every (job, site) pair at once.

        jobs are (key, subject, paper, session, year, sources); the result is
        the set of keys that at least one site answered yes for.
        """
        futures = {}
        for key, subject, paper, session, year, sources in jobs:
            for source in sources:
                url = source.url(subject, paper, session, year, "qp")
                if url:
                    futures[pool.submit(probe, url,
                                        source.headers(subject))] = key
        hits = set()
        for future in concurrent.futures.as_completed(futures):
            state = future.result()
            if state == "yes":
                hits.add(futures[future])
            elif state == "err":
                self.unchecked += 1
        return hits

    def scan_papers(self, subject, year, session):
        """Every paper code any site has, asking all sites at once."""
        found = set()
        jobs = [(paper, subject, paper, session, year, SOURCES)
                for paper in CANDIDATE_PAPERS]
        with concurrent.futures.ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
            found = self.ask_sites(jobs, pool)
        return [paper for paper in CANDIDATE_PAPERS if paper in found]

    def discover(self, subject):
        """Find every year and session that has at least one paper."""
        now = datetime.now()
        years = list(range(now.year + 1, OLDEST_YEAR - 1, -1))
        combos = [(year, session) for year in years
                  for session in ("M/J", "O/N", "F/M")]
        self.say("Checking the past-paper sites for %s (%d-%d) ..."
                 % (subject_label(subject), OLDEST_YEAR, now.year + 1))
        found = {}

        def ask(candidates, paper, sources):
            """Which of these year/session combos have `paper` on any of them."""
            jobs = [(combo, subject, paper, combo[1], combo[0], sources)
                    for combo in candidates]
            with concurrent.futures.ThreadPoolExecutor(
                    max_workers=PROBE_WORKERS) as pool:
                hits = self.ask_sites(jobs, pool)
            missing = []
            for combo in candidates:
                if combo in hits:
                    found.setdefault(combo[0], {})[combo[1]] = True
                else:
                    missing.append(combo)
            return missing

        # Paper 1 is there for nearly every subject, so asking the biggest
        # archive once per year and session answers most of the question.
        missing = ask(combos, "11", DISCOVERY_ORDER[:1])
        if not found:
            # the biggest archive answered nothing at all, so ask them all
            missing = ask(combos, "11", DISCOVERY_ORDER)
        # A session that exists but numbers its papers differently (February/
        # March often has variant 2 only) is worth another look on every site;
        # a year with nothing at all is not.
        if found:
            missing = [combo for combo in missing if combo[0] in found]
        for paper in SENTINELS[1:8]:
            if not missing:
                break
            missing = ask(missing, paper, DISCOVERY_ORDER)
            # a session nothing anywhere has is not going to appear in the
            # next round either
            if paper == "12":
                alive = set(session for year in found.values() for session in year)
                missing = [combo for combo in missing if combo[1] in alive]

        entry = self.entry(subject)
        # keep anything we already knew for combos we could not check this time
        for year, sessions in entry["years"].items():
            for session in sessions:
                found.setdefault(int(year), {}).setdefault(session, True)
        entry["years"] = {str(y): dict(v) for y, v in found.items()}
        entry["checked"] = "" if self.unchecked else now.isoformat(timespec="seconds")
        self.save()
        if found:
            newest = self.newest(subject)
            self.say("  %d year(s) available (%d-%d), newest %d %s"
                     % (len(found), min(found), max(found), newest[0],
                        SESSIONS[newest[1]][2]))
        else:
            self.say("  no papers found on any of the sites for this subject")

    # ---------------- what we already downloaded ----------------
    def record_file(self, name, source, url, path):
        try:
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            size = Path(path).stat().st_size
        except OSError:
            return
        self.data.setdefault("files", {})[name] = {
            "source": source, "url": url, "size": size, "sha256": digest}
        self.save()

    def file_entry(self, name):
        return self.data.get("files", {}).get(name) or {}

    def file_source(self, name):
        return self.file_entry(name).get("source") or "cache"

    def file_url(self, name):
        return self.file_entry(name).get("url")

    def cached_ok(self, name, path):
        """
        Can this cached file be used as it stands?

        The folder is the point: a paper he already pulled must not be
        downloaded again.  So the checks here are local and cheap - the size
        we recorded, and, if the file changed since (a cleaned copy, say),
        whether it still opens as a paper.  A file that fails those is fetched
        again; nothing else is touched.
        """
        entry = self.file_entry(name)
        path = Path(path)
        if not path.exists():
            return False
        try:
            size = path.stat().st_size
        except OSError:
            return False
        if size < 4096:                      # empty or half-written
            return False
        if entry:
            if size == entry.get("size"):
                try:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError:
                    return False
                if digest == entry.get("sha256"):
                    return True
            if opens_as_pdf(path):
                # changed on disk but still a paper: keep it, and remember it
                self.record_file(name, entry.get("source") or "cache",
                                 entry.get("url"), path)
                return True
            return False
        return opens_as_pdf(path)

    # ---------------- remembered bits ----------------
    def title(self, subject, paper):
        return self.entry(subject)["titles"].get(paper)

    def remember_title(self, subject, paper, title):
        if title:
            self.entry(subject)["titles"][paper] = title
            self.save()

    def last(self):
        return self.data.get("last") or {}

    def remember_last(self, subject, year, session, paper):
        self.data["last"] = {"subject": subject, "year": year,
                             "session": session, "paper": paper}
        self.save()


def paper_kind(paper):
    """What sort of paper a component number means."""
    component = paper[0]
    if component == "5":
        return "practical/oral"
    if component == "6":
        return "alternative to practical"
    return "written"


def paper_label(subject, paper, availability):
    """'11   Paper 1 Multiple Choice (Core)   [written]' once the title is known."""
    component = int(paper[0])
    variant = int(paper[1])
    title = availability.title(subject, paper) if availability else None
    if title:
        head = "%s   %s" % (paper, console_safe(title))
    else:
        head = "%s   Paper %d, variant %d" % (paper, component, variant)
    return head


# --------------------------------------------------------------------------
# Reading one paper, and the menus that walk through subject -> paper
# --------------------------------------------------------------------------
def paper_tag(subject, paper, session, year):
    """0680_11_s23 - the name used for the cached files."""
    return "%s_%s_%s%02d" % (subject, paper, SESSIONS[session][0], year % 100)


def read_paper(subject, paper, session, year, cache, availability, debug=False,
               progress=True):
    """Fetch the question paper (checked) and find where its questions start."""
    tag = paper_tag(subject, paper, session, year)
    got = fetch_file("qp", subject, paper, session, year, cache, availability,
                     progress=progress)
    path = got["path"]
    doc = normalise_rotation(pymupdf.open(path))
    starts = find_question_starts(doc)
    info = dict(subject=subject, paper=paper, session=session, year=year,
                qp_url=got["url"], qp_source=got["source"],
                qp_note=got["note"],
                ms_url=None, ms_source=None, tag=tag, path=path, doc=doc,
                starts=starts, available=[s["q"] for s in starts],
                title=paper_title(doc), parts=find_parts(doc, starts))
    info["subs"] = find_subparts(doc, starts, info["parts"])
    # Cambridge removes a picture from some published papers for copyright and
    # leaves a box in its place.  A part holding one of those cannot be
    # answered, so that part is not offered - the rest of the question still is.
    # When the box sits in the shared stem instead, the whole question goes,
    # because every part depends on the stem.
    blocked = []
    blocked_q = []
    for start in starts:
        q = start["q"]
        letters = [item[0] for item in info["parts"].get(q) or []]
        bad = []
        for letter in letters:
            segments = trim_end_matter(
                doc, segments_for_item(doc, starts, info["parts"], q, letter,
                                       info["subs"]))
            if segments and has_removed_figure(doc, segments):
                bad.append(letter)
        whole = trim_end_matter(
            doc, segments_for_item(doc, starts, info["parts"], q, None,
                                   info["subs"]))
        whole_bad = bool(whole) and has_removed_figure(doc, whole)
        if bad and len(bad) < len(letters):
            blocked.extend((q, letter) for letter in bad)
        elif whole_bad:
            blocked_q.append(q)
            blocked.append((q, None))
    if blocked:
        info["blocked"] = blocked
        info["blocked_q"] = blocked_q
        for q, part in blocked:
            if part is None:
                info["available"] = [x for x in info["available"] if x != q]
                info["parts"].pop(q, None)
                info["subs"].pop(q, None)
        part_only = {}
        for q, part in blocked:
            if part is not None:
                part_only.setdefault(q, set()).add(part)
        for q, letters in part_only.items():
            info["parts"][q] = [it for it in info["parts"].get(q, [])
                                if it[0] not in letters]
            for letter in letters:
                (info["subs"].get(q) or {}).pop(letter, None)
        # a question with a part left out cannot be taken whole any more
        info["no_whole"] = sorted(part_only)
    if debug and starts:
        print("   questions found: %s" % info["available"])
    return info


def count_line(info):
    """'This paper has 40 questions (1 to 40).'"""
    available = info["available"]
    if not available:
        return None
    last = available[-1]
    if len(available) == last:
        if last == 1:
            return "This paper has 1 question."
        return "This paper has %d questions (1 to %d)." % (last, last)
    return "This paper has %d questions, numbered up to %d." % (len(available), last)


def paper_heading(info):
    title = info["title"] or "Paper %d, variant %d" % (int(info["paper"][0]),
                                                      int(info["paper"][1]))
    return "%s/%s  %s  -  %s %d" % (info["subject"], info["paper"],
                                    console_safe(title),
                                    SESSIONS[info["session"]][2], info["year"])


def pick_subject(prefill, remembered, cache=None, can_finish=True):
    set_trail("")
    if prefill.get("subject") in SUBJECTS:
        return prefill["subject"]
    options = [(code, paint_code(subject_label(code), subject_colour(index)))
               for index, code in enumerate(sorted(SUBJECTS))]
    count, size = cache_usage(cache) if cache else (0, 0)
    if count:
        options.append((CACHE_KEY,
                        "Downloaded papers on this machine: %d file%s, %s "
                        "- empty that folder"
                        % (count, plural(count), human_size(size))))
    default = remembered if remembered in SUBJECTS else None
    return choose("Subject", options, prompt="Subject", default=default,
                  back=can_finish,
                  back_label="Back - finish with what I have chosen",
                  range_hint="1-%d" % len(SUBJECTS))


def pick_year(avail, subject, prefill, remembered):
    set_trail(subject_label(subject))
    years = avail.years(subject)
    newest = avail.newest(subject)
    if not years:
        print()
        if avail.unchecked:
            print("  Could not reach the past-paper sites just now (network or "
                  "server problem). Nothing is cached, so it will try again next run.")
        else:
            print("  None of the past-paper sites has anything for %s."
                  % subject_label(subject))
            print("  Check the subject name for that code in SUBJECTS at the top "
                  "of this script.")
        raise Back()
    given = prefill.get("year")
    if given and given in years:
        return given
    if given:
        print()
        print("  %d is not available for %s." % (given, subject_label(subject)))
    default = remembered if remembered in years else years[-1]
    options = [(str(year), str(year)) for year in reversed(years)]
    heading = "Year"
    if newest:
        heading = "Year   (newest on these sites: %d %s)" % (
            newest[0], SESSIONS[newest[1]][2])
    if newest and newest[0] < datetime.now().year:
        print()
        print("  No %d papers on any of these sites yet, so %d %s is the newest."
              % (datetime.now().year, newest[0], SESSIONS[newest[1]][2]))
    return int(choose(heading, options, prompt="Year", default=str(default)))


def pick_session(avail, subject, year, prefill, remembered):
    set_trail("%s  >  %d" % (subject_label(subject), year))
    sessions = avail.sessions(subject, year)
    given = prefill.get("session")
    if given and given in sessions:
        return given
    if given:
        print()
        print("  %s is not available in %d." % (SESSIONS[given][2], year))
    default = remembered if remembered in sessions else sessions[0]
    options = [(s, SESSIONS[s][2]) for s in sessions]
    return choose("Session", options, prompt="Session", default=default)


def pick_paper(avail, subject, year, session, prefill, remembered):
    set_trail("%s  >  %d  >  %s"
              % (subject_label(subject), year, SESSIONS[session][2]))
    papers = avail.papers(subject, year, session)
    if not papers:
        print()
        if avail.unchecked:
            print("  Could not reach the past-paper sites just now (network or "
                  "server problem). Try again in a moment.")
        else:
            print("  No papers found for %s in %s %d."
                  % (subject_label(subject), SESSIONS[session][2], year))
        raise Back()
    given = prefill.get("paper")
    if given and given in papers:
        return given
    if given:
        print()
        print("  Paper %s is not available for %s in %s %d."
              % (given, subject_label(subject), SESSIONS[session][2], year))
    # the theory / practical split only means something when both are there
    show_kind = any(paper_kind(p) != "written" for p in papers)
    options = []
    for paper in papers:
        label = paper_label(subject, paper, avail)
        if show_kind:
            label = "%s   [%s]" % (label, paper_kind(paper))
        options.append((paper, label))
    default = remembered if remembered in papers else papers[0]
    return choose("Paper", options, prompt="Paper", default=default)


def parts_with_answers(info, cache, availability):
    """
    The parts that can be cut and whose answers are in the mark scheme.

    A part is only offered when the mark scheme has a row for it, so a part
    never arrives without its marks.  If the mark scheme cannot be read, the
    paper is offered as whole questions only.
    """
    detected = info.get("parts") or {}
    if not detected:
        return {}
    try:
        got = fetch_file("ms", info["subject"], info["paper"], info["session"],
                         info["year"], cache, availability)
        doc = normalise_rotation(pymupdf.open(got["path"]))
        rows = ms_rows(doc, left_margin(doc))
    except Exception:
        return {}
    have = ms_part_labels(rows)
    out = {}
    for q, labels in detected.items():
        keep = [item for item in labels if item[0] in have.get(q, set())]
        if len(keep) >= 2:
            out[q] = keep
    # a sub-part is only offered when the mark scheme has a row of its own,
    # so (i) and (iii) can be picked without (ii) dragging along
    subs_out = {}
    labels_by_q = {}
    for row in rows:
        label = row.get("label") or ""
        labels_by_q.setdefault(row["q"], []).append(label)
    for q, per_part in (info.get("subs") or {}).items():
        if q not in out:
            continue
        letters = [item[0] for item in out[q]]
        for letter, found in per_part.items():
            if letter not in letters:
                continue
            kept = [item for item in found
                    if any(label.startswith("%d(%s)(%s)" % (q, letter, item[0]))
                           for label in labels_by_q.get(q, []))]
            if len(kept) >= 2:
                subs_out.setdefault(q, {})[letter] = kept
    info["subs_ok"] = subs_out
    return out


def pick_questions(info, already, prefill_questions=None):
    trail = "%s  >  %d  >  %s  >  %s/%s" % (
        subject_label(info["subject"]), info["year"],
        SESSIONS[info["session"]][2], info["subject"], info["paper"])
    if already:
        trail += "   (%d already chosen)" % len(already)
    set_trail(trail)
    print()
    print(paint("  " + trail, "dim"))
    print(paint(paper_heading(info), "step"))
    line = count_line(info)
    if line:
        print("  " + line)
    if info.get("blocked"):
        named = []
        whole = set(info.get("blocked_q") or [])
        for q, part in info["blocked"]:
            item = (q, None) if q in whole else (q, part)
            if item not in named:
                named.append(item)
        print(paint("  Not offered: %s - Cambridge removed an image from %s."
                    % (format_selection(named),
                       "it" if len(named) == 1 else "them"), "warn"))
    parts = info.get("parts_ok") or {}
    subs = info.get("subs_ok") or {}
    if parts:
        for q in info["available"]:
            letters = parts.get(q)
            if letters:
                print("  Question %-3d parts %s" % (q, " ".join(item[0] for item in letters)))
                for item in letters:
                    found = (subs.get(q) or {}).get(item[0]) or []
                    if found:
                        print("      (%s) is split into %s"
                              % (item[0], " ".join("(%s)" % sub[0] for sub in found)))
            else:
                print("  Question %-3d whole question only" % q)
        print("  Pick a whole question (2), a part (2a) or a sub-part (2a.iii).")
    else:
        print("  No parts in this paper: whole questions only.")
    if already:
        print("  Already in the pack from this paper: %s" % format_selection(already))
    remaining = [item for item in available_items(info, parts) if item not in already]
    if not remaining:
        print("  Everything from this paper is already in the pack.")
        return []

    default_questions = None
    if prefill_questions:
        usable = [item for item in prefill_questions if item in remaining]
        if usable:
            default_questions = usable
    suffix = ""
    if default_questions:
        suffix = " [Enter = %s]" % format_selection(default_questions)

    while True:
        try:
            raw = input(paint("Questions or parts (e.g. 1-5, 2a, 3(b), 2a.iii, all)%s: "
                              % suffix, "prompt")).strip()
        except EOFError:
            raise Quit()
        low = raw.lower()
        if not raw and default_questions:
            chosen = list(default_questions)
        elif not raw:
            print("  Type the question numbers, e.g. 1-5 or 1,2,7, or all.")
            continue
        elif low in ("b", "back"):
            raise Back()
        elif low in ("q", "quit", "exit"):
            raise Quit()
        elif low in ("all", "a", "*"):
            chosen = list(remaining)
        else:
            try:
                chosen = parse_selection(
                    raw, {q: [item[0] for item in labels]
                          for q, labels in parts.items()},
                    {q: {letter: [sub[0] for sub in found]
                         for letter, found in per.items()}
                     for q, per in subs.items()})
            except ValueError as exc:
                print("  %s" % exc)
                continue
        too_big = [q for q, part in chosen if q not in info["available"]]
        if too_big:
            print("  This paper only goes up to question %d, so %s cannot be used."
                  % (info["available"][-1],
                     ", ".join(str(q) for q in too_big)))
            continue
        not_there = [item for item in chosen
                     if item not in available_items(info, parts)]
        if not_there:
            whole_gone = [q for q, part in not_there
                          if part is None and q in set(info.get("no_whole") or [])]
            if whole_gone:
                for q in whole_gone:
                    letters = [it[0] for it in (parts.get(q) or [])]
                    print("  Question %d has a part Cambridge removed an image from, "
                          "so pick its parts instead: %s"
                          % (q, ", ".join("%d%s" % (q, letter) for letter in letters)))
                not_there = [item for item in not_there if item[0] not in whole_gone]
            if not_there:
                print("  Not in this paper: %s" % format_selection(not_there))
            continue
        # a part already covers its sub-parts: keep the part, say so, and
        # never cut the same lines twice
        # only a part chosen whole covers its sub-parts; a sub-part chosen on
        # its own is not covered by itself
        # a whole question already covers all of its parts, and "all" lists
        # both, so keep the whole question and drop the parts it covers
        whole_questions = {q for q, part in chosen if not part}
        inside_q = [item for item in chosen if item[1] and item[0] in whole_questions]
        if inside_q:
            print("  Already inside the whole question: %s"
                  % format_selection(inside_q))
            chosen = [item for item in chosen if item not in inside_q]
        whole_parts = {(q, split_part(part)[0]) for q, part in chosen
                       if part and not split_part(part)[1]}
        covered = [item for item in chosen
                   if item[1] and split_part(item[1])[1]
                   and (item[0], split_part(item[1])[0]) in whole_parts]
        if covered:
            print("  Already inside the whole part: %s"
                  % format_selection(covered))
            chosen = [item for item in chosen if item not in covered]
        dupes = [item for item in chosen if item in already]
        if dupes:
            print("  Already in the pack, so skipped: %s" % format_selection(dupes))
            chosen = [item for item in chosen if item not in already]
        if not chosen:
            print("  Nothing new to add.")
            continue
        return chosen


def after_menu(remaining):
    """What to do once a set of questions has been added."""
    # fixed numbers, so the same key always means the same thing
    options = [("more", "More questions from this paper"),
               ("paper", "A different paper"),
               ("build", "Build the PDFs now")]
    while True:
        try:
            action = choose("What next?", options, prompt="Next",
                            back_label="Back - change the questions just added")
        except Back:
            return "undo"
        if action == "more" and not remaining:
            print(paint("  Every question from this paper is already in the pack.",
                        "warn"))
            continue
        return action


def available_items(info, parts):
    """Everything this paper can offer: whole questions, and the parts of those that split."""
    items = []
    subs = info.get("subs_ok") or {}
    no_whole = set(info.get("no_whole") or [])
    for q in info["available"]:
        if q not in no_whole:
            items.append((q, None))
        for item in parts.get(q) or []:
            items.append((q, item[0]))
            for sub in (subs.get(q) or {}).get(item[0]) or []:
                items.append((q, "%s(%s)" % (item[0], sub[0])))
    return items


def questions_of(picks, key):
    out = []
    for pick in picks:
        if (pick["subject"], pick["year"], pick["session"], pick["paper"]) == key:
            for item in pick["questions"]:
                if item not in out:
                    out.append(item)
    return sorted(out, key=lambda item: (item[0], item[1] or ""))


def merge_picks(picks):
    """One spec per paper, with every question chosen from it, in order."""
    merged = []
    where = {}
    for pick in picks:
        key = (pick["subject"], pick["paper"], pick["session"], pick["year"])
        if key in where:
            target = merged[where[key]]
            for item in pick["questions"]:
                if item not in target["questions"]:
                    target["questions"].append(item)
            target["questions"].sort(key=lambda item: (item[0], item[1] or ""))
        else:
            where[key] = len(merged)
            merged.append(dict(pick, questions=sorted(
                pick["questions"], key=lambda item: (item[0], item[1] or ""))))
    return merged


def prepared_papers(read):
    """{tag: info} for the papers the menus already read."""
    out = {}
    for (subject, year, session, paper), info in read.items():
        if info is not None:
            out[paper_tag(subject, paper, session, year)] = info
    return out


def wizard(outdir, prefill, debug=False, cache=None):
    """The menu flow. Returns the specs to build."""
    cache = Path(cache) if cache else default_cache_dir()
    avail = Availability(cache, say=lambda text: print("  " + text))
    picks = []
    read = {}
    remembered = avail.last()

    print()
    print(paint("Cambridge IGCSE past-paper question pack   v%s" % VERSION,
                "title"))
    lines = script_line_count()
    print("Running %s%s" % (Path(__file__).resolve(),
                           ", %d lines" % lines if lines else ""))
    kept, kept_size = cache_usage(cache)
    if kept:
        print(paint("Papers already downloaded: %d file%s, %s in %s"
                    % (kept, plural(kept), human_size(kept_size), cache), "dim"))
    print(paint("=" * 60, "dim"))

    while True:                                     # subject
        try:
            subject = pick_subject(prefill, remembered.get("subject"), cache,
                                   can_finish=bool(picks))
        except Back:
            break
        if subject == CACHE_KEY:
            manage_cache(cache)
            continue
        prefill.pop("subject", None)     # each answer from the command line
                                         # is used once, so Back shows the menu
        while True:                                 # year
            try:
                year = pick_year(avail, subject, prefill, remembered.get("year"))
            except Back:
                break
            prefill.pop("year", None)
            while True:                             # session
                try:
                    session = pick_session(avail, subject, year, prefill,
                                           remembered.get("session"))
                except Back:
                    break
                prefill.pop("session", None)
                while True:                         # paper
                    try:
                        paper = pick_paper(avail, subject, year, session, prefill,
                                           remembered.get("paper"))
                    except Back:
                        break
                    prefill.pop("paper", None)
                    key = (subject, year, session, paper)
                    while True:                     # questions from this paper
                        if key not in read:
                            print()
                            print(paint("  Reading %s/%s ..." % (subject, paper),
                                        "dim"))
                            try:
                                read[key] = read_paper(subject, paper, session,
                                                       year, cache, avail, debug)
                            except PaperUnavailable as exc:
                                print(paint("  " + exc.report().replace("\n", "\n  "),
                                            "error"))
                                read[key] = None
                            except SystemExit as exc:
                                print(paint("  " + str(exc).replace("\n", "\n  "),
                                            "error"))
                                read[key] = None
                        info = read[key]
                        if info is not None and "parts_ok" not in info:
                            info["parts_ok"] = parts_with_answers(info, cache, avail)
                        if info is None:
                            break                   # back to the paper menu
                        if not info["available"]:
                            print()
                            print(paint("  Could not find where the questions start in "
                                        "%s/%s." % (subject, paper), "error"))
                            print(paint("  The paper may be a scan, or number its "
                                        "questions in a way this script does not read. "
                                        "Nothing was added.", "warn"))
                            break
                        already = questions_of(picks, key)
                        try:
                            chosen = pick_questions(info, already,
                                                    prefill.get("questions"))
                        except Back:
                            break               # back to the paper menu
                        prefill.pop("questions", None)
                        picks.append(dict(subject=subject, paper=paper,
                                          year=year, session=session,
                                          questions=list(chosen)))
                        avail.remember_title(subject, paper, info["title"])
                        avail.remember_last(subject, year, session, paper)
                        print()
                        print(paint("  Added: %s/%s, %s %d, %s"
                                    % (subject, paper, SESSIONS[session][2], year,
                                       format_selection(chosen)), "chosen"))
                        already_now = questions_of(picks, key)
                        remaining = [item for item in available_items(
                            info, info.get("parts_ok") or {})
                            if item not in already_now]
                        action = after_menu(remaining)
                        if action == "more":
                            continue
                        if action == "undo":
                            picks.pop()
                            continue
                        if action == "paper":
                            break
                        if avail.unchecked:
                            print(paint("  (%d availability check(s) could not be "
                                        "completed; they will be retried next run.)"
                                        % avail.unchecked, "warn"))
                        return merge_picks(picks), prepared_papers(read)

    if not picks:
        print()
        print(paint("Nothing chosen, so nothing was written.", "warn"))
        return [], {}
    return merge_picks(picks), prepared_papers(read)


# --------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------
def normalise_rotation(doc):
    """
    Pages saved with a /Rotate flag report text in the unrotated frame while
    page.rect is already swapped. Baking the rotation in keeps every coordinate
    in one frame, so crops land where the text is.
    """
    for page in doc:
        if page.rotation:
            try:
                page.remove_rotation()
            except Exception:
                page.set_rotation(0)
    return doc


def subject_folder(code):
    """('Physics-0625', 'IGCSE') for a subject code."""
    entry = SUBJECTS[code]
    if isinstance(entry, (tuple, list)):
        name, level = entry[0], entry[1]
    else:
        name, level = entry, DEFAULT_LEVEL
    return "%s-%s" % (name.replace(" ", "-"), code), level


def file_name(subject, paper, session, year, kind):
    """0625_11_s20_qp.pdf - the name Cambridge itself gives the file."""
    return "%s_%s_%s%02d_%s.pdf" % (subject, paper, SESSIONS[session][0],
                                    year % 100, kind)


# --------------------------------------------------------------------------
# Where the papers come from
#
# Four sites carry the same Cambridge files, so a site being down, or behind,
# no longer stops the run.  They are tried in turn, and a file is only used
# after it has been checked: a complete PDF whose cover names the same subject
# code, paper, session and year that was asked for, and whose page count
# matches the one printed on that cover.  A wrong or half-downloaded file is
# thrown away and the next site is tried, so a question is never cut out of a
# file that is not the paper it claims to be.
# --------------------------------------------------------------------------
class Source:
    def __init__(self, name, build, referer=None):
        self.name = name
        self.build = build
        self.referer = referer

    def url(self, subject, paper, session, year, kind):
        try:
            return self.build(subject, paper, session, year, kind)
        except (KeyError, IndexError, ValueError, TypeError):
            return None

    def headers(self, subject):
        """
        Extra request headers this site insists on, or None.

        pastopic's file host answers 403 with a bot-check page unless the
        request looks like it came from the site itself.
        """
        if not self.referer:
            return None
        try:
            return {"Referer": self.referer % subject}
        except (TypeError, ValueError):
            return {"Referer": self.referer}


def _papacambridge(subject, paper, session, year, kind):
    return ("https://pastpapers.papacambridge.com/directories/CAIE/"
            "CAIE-pastpapers/upload/%s_%s%02d_%s_%s.pdf"
            % (subject, SESSIONS[session][0], year % 100, kind, paper))


def _caiefinder(subject, paper, session, year, kind):
    entry = SUBJECTS[subject]
    name = entry if isinstance(entry, str) else entry[0]
    level = subject_folder(subject)[1]
    return ("https://caiefinder.com/pastpapers/pdf/%s/%s%%20(%s)/%d/"
            "%s_%s%02d_%s_%s.pdf"
            % (level, name.replace(" ", "%20"), subject, year, subject,
               SESSIONS[session][0], year % 100, kind, paper))


def _smartexamresources(subject, paper, session, year, kind):
    return ("https://www.smartexamresources.com/files/%s_%s%02d_%s_%s.pdf"
            % (subject, SESSIONS[session][0], year % 100, kind, paper))


PASTOPIC_SESSIONS = {"F/M": "m", "M/J": "s", "O/N": "w"}


def _pastopic(subject, paper, session, year, kind):
    """
    pastopic keeps the files on its own host, named subject_session_kind_paper.

    The session is one letter: m February/March, s May/June, w October/November.
    """
    return ("https://files.pastopic.com/cambridge/%s/%s_%s%02d_%s_%s.pdf"
            % (subject, subject, PASTOPIC_SESSIONS[session], year % 100,
               kind, paper))


# XtremePapers keeps the same Cambridge files on its own host, one folder per
# subject named "Physics (0625)" and one flat file per paper, so a link needs
# no year folder and answers a HEAD at once.
XTREME_FOLDERS = {
    "0625": "Physics (0625)",
    "0610": "Biology (0610)",
    "0620": "Chemistry (0620)",
    "0580": "Mathematics (0580)",
    "0455": "Economics (0455)",
    "0452": "Accounting (0452)",
    "0450": "Business Studies (0450)",
    "0478": "Computer Science (0478)",
    "0680": "Environmental Management (0680)",
    "0417": "Information and Communication Technology (0417)",
    "0471": "Travel & Tourism (0471)",
    "0500": "English - First Language (0500)",
    "0510": "English as a Second Language (Speaking endorsement) (0510)",
}


def _xtreme(subject, paper, session, year, kind):
    folder = XTREME_FOLDERS[subject]
    return ("https://papers.xtremepape.rs/CAIE/IGCSE/%s/%s_%s%02d_%s_%s.pdf"
            % (urllib.parse.quote(folder), subject, SESSIONS[session][0],
               year % 100, kind, paper))


# igexams files sit in a year folder and a session folder with an underscore:
# o_level_igcse/Physics/2011/2011 May_June/0625_s11_qp_11.pdf
IGEXAMS_FOLDERS = {
    "0625": "Physics",
    "0610": "Biology",
    "0620": "Chemistry",
    "0455": "Economics",
    "0452": "Accounting",
    "0417": "Information_Communication_Technology",
    "0450": "Business_Studies",
    "0471": "Travel_and_Tourism",
    "0510": "English_Second_Language",
}
IGEXAMS_SESSIONS = {"M/J": "May_June", "O/N": "Oct_Nov", "F/M": "Feb_March"}


def _igexams(subject, paper, session, year, kind):
    folder = IGEXAMS_FOLDERS[subject]
    return ("https://igexams.com/wp-content/uploads/o_level_igcse/%s/%d/%d%%20%s/"
            "%s_%s%02d_%s_%s.pdf"
            % (folder, year, year, IGEXAMS_SESSIONS[session], subject,
               SESSIONS[session][0], year % 100, kind, paper))



# Backup sources kept from the CIE PACK web version. They sit behind the
# engine's own sources and every file they serve passes the same cover,
# identity and page-count checks before it is used.
def _pastpapers_co(subject, paper, session, year, kind):
    sess_letter, folder_suffix, _label = SESSIONS[session]
    subject_dir, level = subject_folder(subject)
    folder = "%s/%s-%s" % (subject_dir, year, folder_suffix)
    return ("https://pastpapers.co/caie/%s/%s/%s_%s%02d_%s_%s.pdf"
            % (level, folder, subject, sess_letter, year % 100, kind, paper))


def _dynamicpapers(subject, paper, session, year, kind):
    return ("https://dynamicpapers.com/wp-content/uploads/2015/09/"
            "%s_%s%02d_%s_%s.pdf?dl=1"
            % (subject, SESSIONS[session][0], year % 100, kind, paper))


def _sparkl(subject, paper, session, year, kind):
    return ("https://asset.sparkl.me/pb/cms_content/past_papers/"
            "%s_%s%02d_%s_%s.pdf"
            % (subject, SESSIONS[session][0], year % 100, kind, paper))


PASTPAPERS_CO = Source("pastpapers.co", _pastpapers_co)
SPARKL = Source("sparkl", _sparkl)
DYNAMICPAPERS = Source("dynamicpapers", _dynamicpapers)

PAPACAMBRIDGE = Source("papacambridge", _papacambridge)
CAIEFINDER = Source("caiefinder", _caiefinder)
XTREME = Source("xtremepape.rs", _xtreme)
IGEXAMS = Source("igexams", _igexams)
SMARTEXAMRESOURCES = Source("smartexamresources", _smartexamresources)
PASTOPIC = Source("pastopic", _pastopic, referer="https://pastopic.com/cambridge/%s/papers")

# The order files are taken in: the sites that serve Cambridge's own PDFs
# first.  papacambridge stamps a watermark across some of its copies, so it
# only answers when the clean ones do not have the paper.  Every file is
# checked the same way whichever site it came from.
SOURCES = [CAIEFINDER, PAPACAMBRIDGE, XTREME, IGEXAMS, PASTOPIC,
           SMARTEXAMRESOURCES, PASTPAPERS_CO, SPARKL, DYNAMICPAPERS]

# For "what exists", the widest archive answers first so that one question per
# year and session settles most of it.
DISCOVERY_ORDER = [PAPACAMBRIDGE, CAIEFINDER, XTREME, IGEXAMS, PASTOPIC,
                  SMARTEXAMRESOURCES, PASTPAPERS_CO, SPARKL, DYNAMICPAPERS]

SESSION_WORDS = {"M/J": "May/June", "O/N": "October/November",
                 "F/M": "February/March"}
# A cover may name only one of the two months.  Every 2021 February/March
# mark scheme says "March 2021" on its cover, while its question paper says
# "February/March 2021", so the full phrase alone would throw the mark scheme
# away as the wrong paper.
SESSION_WORDS_ALT = {"M/J": ("May/June", "June"),
                     "O/N": ("October/November", "November"),
                     "F/M": ("February/March", "March")}
KIND_WORDS = {"qp": "question paper", "ms": "mark scheme"}


class FetchError(Exception):
    """This site could not give us the file."""


class PaperUnavailable(Exception):
    """No site could give us a usable copy of this file."""

    def __init__(self, what, reasons):
        self.what = what
        self.reasons = reasons
        Exception.__init__(self, what)

    def report(self):
        lines = ["%s is not on any of the sites this script uses." % self.what]
        for reason in self.reasons:
            lines.append("  " + reason)
        return "\n".join(lines)


def remove_file(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


def download_file(url, dest, progress=False, headers=None):
    """Fetch url into dest. Raises FetchError with a short reason."""
    sent = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "cambridge-question-pack/3.0",
        "Accept": "application/pdf,*/*",
    }
    sent.update(headers or {})
    request = urllib.request.Request(url, headers=sent)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "html" in content_type:
                raise FetchError("a web page came back, not a PDF")
            total = int(response.headers.get("Content-Length") or 0)
            chunks = []
            got = 0
            shown = -10
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                got += len(chunk)
                if progress and total > 150000:
                    percent = got * 100 // total
                    if percent >= shown + 10:
                        shown = percent
                        print(paint("\r   %3d%% of %d KB"
                                    % (percent, total // 1024), "dim"), end="")
            data = b"".join(chunks)
            if progress and total > 150000:
                print(paint("\r   %d KB downloaded          "
                            % (len(data) // 1024), "dim"))
    except FetchError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FetchError("not there (404)")
        raise FetchError("HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise FetchError("no connection (%s)" % getattr(exc, "reason", exc))
    except Exception as exc:                      # timeouts, resets, ...
        raise FetchError("download failed (%s)" % exc)
    if total and len(data) != total:
        raise FetchError("cut short (%d of %d bytes)" % (len(data), total))
    if not data:
        raise FetchError("nothing came back")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def check_pdf(path, subject, paper, session, year, kind):
    """
    (problem, note) for a downloaded file.

    problem is None when the file may be used, otherwise a short reason.  note
    carries something worth saying about a file that was accepted.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return "the file was not written", None
    if size < 30000:
        return "only %d bytes" % size, None
    with open(path, "rb") as handle:
        head = handle.read(5)
        handle.seek(max(0, size - 4096))
        tail = handle.read()
    if head != b"%PDF-":
        return "not a PDF", None
    if b"%%EOF" not in tail:
        return "the end of the file is missing", None
    try:
        doc = pymupdf.open(path)
        pages = doc.page_count
        cover = re.sub(r"\s+", " ", doc[0].get_text())
        doc[pages - 1].get_text()      # a truncated file usually fails here
    except Exception as exc:
        return "cannot be opened (%s)" % exc, None
    if pages < 2:
        return "only %d page" % pages, None
    if len(cover.strip()) < 30:
        # a scan: there is no text on the cover to check against
        return None, "the cover has no readable text, so it was only checked " \
                     "for being a complete PDF"
    if ("%s/%s" % (subject, paper)) not in cover:
        return "its cover does not say %s/%s" % (subject, paper), None
    if str(year) not in cover:
        return "its cover does not say %d" % year, None
    words = SESSION_WORDS[session]
    if not any(w.lower() in cover.lower() for w in SESSION_WORDS_ALT[session]):
        return "its cover does not say %s" % words, None
    # The cover may print "Paper 1", "Paper 11" (the whole component code, as
    # Accounting did until 2012) or, for Travel & Tourism, "Core Module" and
    # "Extended Module" instead of a paper number at all.
    named = (re.search(r"Paper\s*%s(?![0-9])" % re.escape(str(paper)), cover)
             or re.search(r"Paper\s*%s(?![0-9])" % paper[0], cover)
             or re.search(r"(Core|Extended)\s+(Module|Paper)", cover, re.I))
    if not named:
        return "its cover does not say Paper %s" % paper[0], None
    # The cover states how long the paper is: "has 16 pages", or "consists of
    # 14 printed pages and 2 blank pages".  A file with fewer pages than that
    # is incomplete; more is fine (some copies carry extra blank pages).
    stated = re.search(r"document (?:has|consists of) (\d+) (?:printed )?pages"
                       r"(?: and (\d+) blank pages?)?", cover, re.I)
    if stated:
        expected = int(stated.group(1)) + int(stated.group(2) or 0)
        if pages < expected:
            return ("its cover says %d pages but the file has %d"
                    % (expected, pages)), None
    return None, None


# --------------------------------------------------------------------------
# Removing the tiled site watermark from downloaded copies
# --------------------------------------------------------------------------
# Some sites re-serve Cambridge papers with a see-through "PapaCambridge"
# tiled across every page, plus a footer line naming the site.  The tiles are
# not annotations or images: they are ordinary vector text drawn inside a
# q ... Q block that first sets a barely-visible ExtGState (/ca about 0.05).
# So: find those faint graphics states, delete the whole block that uses one,
# then redact the footer text that is left over.  Everything else is kept, and
# a page that loses its real content is put back as it came.
FAINT_ALPHA = 0.1                 # ExtGState /ca below this is a ghost overlay
WATERMARK_WORDS = ("papacambridge", "downloaded from",
                   "re-uploading", "re-hosting", "mirroring this file",
                   "unauthorised and traceable", "licensed for hosting",
                   "trace id: pc-")


def _content_tokens(data):
    """
    Split a PDF content stream into (kind, text, start, end) tokens.

    Strings, comments and inline images stay single opaque tokens so nothing
    inside them can be mistaken for an operator.
    """
    tokens = []
    i, n = 0, len(data)
    space = b"\x00\t\n\x0c\r "
    delims = b"()<>[]{}/%"
    while i < n:
        ch = data[i:i + 1]
        if ch in space:
            i += 1
            continue
        if ch == b"%":
            while i < n and data[i:i + 1] not in b"\r\n":
                i += 1
            continue
        if ch == b"(":
            start, depth = i, 1
            i += 1
            while i < n and depth:
                c = data[i:i + 1]
                if c == b"\\":
                    i += 2
                    continue
                if c == b"(":
                    depth += 1
                elif c == b")":
                    depth -= 1
                i += 1
            tokens.append(("string", data[start:i], start, i))
            continue
        if ch == b"<" and data[i:i + 2] == b"<<":
            tokens.append(("op", b"<<", i, i + 2))
            i += 2
            continue
        if ch == b">" and data[i:i + 2] == b">>":
            tokens.append(("op", b">>", i, i + 2))
            i += 2
            continue
        if ch == b"<":
            start = i
            i += 1
            while i < n and data[i:i + 1] != b">":
                i += 1
            i += 1
            tokens.append(("string", data[start:i], start, i))
            continue
        if ch in b"[]{}":
            tokens.append(("op", ch, i, i + 1))
            i += 1
            continue
        if ch == b"/":
            start = i
            i += 1
            while (i < n and data[i:i + 1] not in space
                   and data[i:i + 1] not in delims):
                i += 1
            tokens.append(("name", data[start:i], start, i))
            continue
        start = i
        while (i < n and data[i:i + 1] not in space
               and data[i:i + 1] not in delims):
            i += 1
        if i == start:
            i += 1
        tokens.append(("op", data[start:i], start, i))
        if tokens[-1][1] == b"BI":          # inline image: skip its raw bytes
            end = data.find(b"EI", i)
            while end != -1 and not (
                    data[end - 1:end] in space and
                    data[end + 2:end + 3] in space + b""):
                end = data.find(b"EI", end + 2)
            if end == -1:
                i = n
            else:
                i = end + 2
            tokens.append(("op", b"EI", i - 2, i))
    return tokens


def faint_states(doc, page):
    """Names (with the leading slash) of the page's nearly invisible states."""
    names = set()
    kind, value = doc.xref_get_key(page.xref, "Resources/ExtGState")
    if kind == "xref":
        try:
            xref = int(value.split()[0])
        except (ValueError, IndexError):
            return names
        for key in doc.xref_get_keys(xref):
            alpha = doc.xref_get_key(xref, "%s/ca" % key)
            try:
                if alpha[0] in ("float", "int") and float(alpha[1]) < FAINT_ALPHA:
                    names.add("/" + key)
            except (TypeError, ValueError):
                continue
    elif kind == "dict":
        for name, body in re.findall(r"/([^\s/<>\[\]()]+)\s*<<(.*?)>>", value, re.S):
            found = re.search(r"/ca\s+([0-9.]+)", body)
            if found:
                try:
                    if float(found.group(1)) < FAINT_ALPHA:
                        names.add("/" + name)
                except ValueError:
                    continue
    return names


def _strip_faint_blocks(data, faint):
    """Delete every q ... Q block that paints with one of the faint states."""
    if not faint:
        return data, 0
    tokens = _content_tokens(data)
    closes = {}
    stack = []
    for index, token in enumerate(tokens):
        if token[0] != "op":
            continue
        if token[1] == b"q":
            stack.append(index)
        elif token[1] == b"Q" and stack:
            closes[stack.pop()] = index
    spans = []
    stack = []
    for index, token in enumerate(tokens):
        if token[0] == "op" and token[1] == b"q":
            stack.append(index)
            continue
        if token[0] == "op" and token[1] == b"Q":
            if stack:
                stack.pop()
            continue
        if token[0] != "name" or token[1].decode("latin-1") not in faint:
            continue
        nxt = tokens[index + 1] if index + 1 < len(tokens) else None
        if not nxt or nxt[0] != "op" or nxt[1] != b"gs" or not stack:
            continue
        opened = stack[-1]
        closed = closes.get(opened)
        if closed is None:
            continue
        spans.append((tokens[opened][2], tokens[closed][3]))
    if not spans:
        return data, 0
    spans.sort()
    merged = [list(spans[0])]
    for start, end in spans[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    pieces, position = [], 0
    for start, end in merged:
        pieces.append(data[position:start])
        position = end
    pieces.append(data[position:])
    return b"".join(pieces), len(merged)


def _watermark_lines(page):
    """Rects of printed lines that name the download site."""
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            text = "".join(span.get("text", "") for span in line["spans"]).lower()
            if any(word in text for word in WATERMARK_WORDS):
                out.append(pymupdf.Rect(line["bbox"]))
    return out


def strip_watermark(path):
    """
    Clean a downloaded copy in place.  Returns a short note, or None if the
    file needed nothing (or could not be cleaned safely and was left alone).

    Two jobs, both safe to repeat: drop the ghost overlay blocks, then redact
    the site's printed lines.  A copy cleaned by an older version still gets
    the second job done, because it is only the text that is left.
    """
    path = Path(path)
    try:
        doc = pymupdf.open(path)
    except Exception:
        return None
    if doc.needs_pass:
        doc.close()
        return None
    words_before = [len(page.get_text("words")) for page in doc]
    blocks = 0
    working = path

    def drop(temp):
        """Remove a working copy - never the file itself."""
        if Path(temp) != path:
            remove_file(temp)
    try:
        for page in doc:
            faint = faint_states(doc, page)
            if not faint:
                continue
            for xref in page.get_contents():
                try:
                    data = doc.xref_stream(xref)
                except Exception:
                    continue
                if not data:
                    continue
                cleaned, count = _strip_faint_blocks(data, faint)
                if count:
                    doc.update_stream(xref, cleaned)
                    blocks += count
        if blocks:
            working = path.with_name(path.name + ".wm")
            doc.save(str(working), garbage=3, deflate=True)
    except Exception:
        drop(working)
        return None
    finally:
        try:
            doc.close()
        except Exception:
            pass

    lines = 0
    try:
        doc = pymupdf.open(str(working))
        for page in doc:
            # Twice: a line can be clipped by the box of the line above it,
            # and the leftover piece then needs removing as well.
            for _ in range(3):
                rects = _watermark_lines(page)
                if not rects:
                    break
                for rect in rects:
                    page.add_redact_annot(rect, fill=(1, 1, 1))
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
                lines += len(rects)
        words_after = [len(page.get_text("words")) for page in doc]
        # A page that lost its real content means we cut the wrong thing.
        for before, after in zip(words_before, words_after):
            if before >= 20 and after < before * 0.5:
                doc.close()
                drop(working)
                return None
        if not lines:
            doc.close()
            if blocks:
                working.replace(path)
                return ("site watermark removed (%d overlay blocks)"
                        % blocks)
            drop(working)
            return None
        final = path.with_name(path.name + ".clean")
        doc.save(str(final), garbage=3, deflate=True)
        doc.close()
    except Exception:
        drop(working)
        remove_file(path.with_name(path.name + ".clean"))
        return None
    drop(working)
    final.replace(path)
    if blocks:
        return ("site watermark removed (%d overlay blocks, %d site lines)"
                % (blocks, lines))
    return "site notice lines removed (%d)" % lines


def fetch_file(kind, subject, paper, session, year, cache, availability,
               progress=False):
    """
    One checked file in the cache, from the first site that can supply it.

    Returns {path, source, url, note, from_cache}.  Raises PaperUnavailable
    when no site can give a copy that passes the checks.
    """
    name = file_name(subject, paper, session, year, kind)
    dest = Path(cache) / name
    if dest.exists():
        if availability.cached_ok(name, dest):
            note = strip_watermark(dest)
            if note:                      # an older copy kept in the cache
                availability.record_file(name, availability.file_source(name),
                                         availability.file_url(name), dest)
            return dict(path=dest, source=availability.file_source(name),
                        url=availability.file_url(name), note=note,
                        from_cache=True)
        remove_file(dest)          # something changed on disk: fetch it again
    reasons = []
    for source in SOURCES:
        url = source.url(subject, paper, session, year, kind)
        if not url:
            continue
        part = dest.with_name(name + ".part")
        try:
            download_file(url, part, progress, source.headers(subject))
        except FetchError as exc:
            reasons.append("%s: %s" % (source.name, exc))
            remove_file(part)
            continue
        problem, note = check_pdf(part, subject, paper, session, year, kind)
        if problem:
            reasons.append("%s: %s" % (source.name, problem))
            remove_file(part)
            continue
        cleaned = strip_watermark(part)
        if cleaned:
            note = ("%s; %s" % (note, cleaned)) if note else cleaned
        part.replace(dest)
        availability.record_file(name, source.name, url, dest)
        return dict(path=dest, source=source.name, url=url, note=note,
                    from_cache=False)
    raise PaperUnavailable(
        "The %s/%s %s %d %s"
        % (subject, paper, SESSION_WORDS[session], year, KIND_WORDS[kind]),
        reasons)


# --------------------------------------------------------------------------
# Reading the page layout
# --------------------------------------------------------------------------
def junk_rects(page):
    """Rects of the 5pt barcode/OCR leftovers that are printed invisibly."""
    spans = [span for block in page.get_text("dict")["blocks"]
             if block.get("type") == 0
             for line in block["lines"] for span in line["spans"]]
    sizes = sorted(span["size"] for span in spans if span["size"] > 3)
    typical = sizes[len(sizes) // 4] if sizes else 11.0
    # Old papers may store the whole body at half scale; then 5pt is body
    # text, not invisible junk. (Fix kept from the CIE PACK web version;
    # Biology 2011 papers read as zero questions without it.)
    limit = 6.0 if typical >= 9.5 else typical * 0.8
    return [pymupdf.Rect(span["bbox"]) for span in spans
            if span["size"] < limit]


def content_words(page):
    """Words that belong to the printed body: no page-number band, no margin strip."""
    width = page.rect.width
    junk = junk_rects(page)
    out = []
    for w in page.get_text("words"):
        if (w[3] - w[1]) > 60:          # the vertical "DO NOT WRITE IN THIS MARGIN" strip
            continue
        if w[1] < TOP_LIMIT:            # page number, barcode, running head
            continue
        if w[2] < 25 or w[0] > width - 25:   # left/right margin strips
            continue
        if any(ord(ch) < 32 for ch in w[4]):  # invisible characters
            continue
        if junk and any(r.intersects(pymupdf.Rect(w[:4])) for r in junk):
            continue
        out.append(w)
    return out


def content_bottom(page):
    """Lowest y that still belongs to the body (just above the © footer)."""
    ys = [w[1] for w in page.get_text("words") if w[4].startswith("©")]
    return (min(ys) - 8) if ys else page.rect.height - 25


def span_sizes(page):
    sizes = {}
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            for span in line["spans"]:
                x0, y0 = span["bbox"][0], span["bbox"][1]
                sizes[(round(x0, 1), round(y0, 1))] = span["size"]
    return sizes


def left_margin(doc):
    """Left edge of the printed column, measured across the whole document."""
    xs = []
    for page in doc:
        for w in content_words(page):
            if w[0] > 25:
                xs.append(w[0])
    return min(xs) if xs else 40.0


def digit_candidates(doc):
    """
    Every bare 1-2 digit word that starts a line in the left part of a page,
    in reading order, as (page, y, x, number).  Collected once: both the
    column guess and the question search read from here.
    """
    out = []
    for pno in range(1, len(doc)):          # page 1 is the cover
        page = doc[pno]
        words = content_words(page)
        if not words:
            continue
        sizes = span_sizes(page)
        found = []
        for w in words:
            text = w[4].strip()
            if not re.fullmatch(r"\d{1,2}", text):
                continue
            if w[0] > 130:
                continue
            if any(o is not w and o[0] < w[0] - 1 and abs(o[1] - w[1]) < 3
                   for o in words):
                continue
            size = sizes.get((round(w[0], 1), round(w[1], 1)))
            # Half-scale old papers: judge against this page's body size.
            body = sorted(v for v in sizes.values() if v > 3)
            typical = body[len(body) // 4] if body else 11.0
            if size is not None and size < min(9.5, typical * 0.85):
                continue
            found.append((w[1], w[0], int(text)))
        found.sort()
        for y, x, number in found:
            out.append((pno, y, x, number))
    return out


def run_length(candidates, left, tol=14.0):
    """How far 1, 2, 3 ... counts up in the column at `left`."""
    expected = 1
    for (pno, y, x, number) in candidates:
        if not (left - 2 <= x <= left + tol):
            continue
        if number == expected:
            expected += 1
    return expected - 1


def number_column(doc, candidates=None):
    """
    The x where question numbers sit.

    They are the leftmost column of bare 1-2 digit words that counts up
    1, 2, 3 ...  Counting alone is not enough: a table of sub-part numbers
    ("1", "2", "3" inside one question) can outnumber the real question
    numbers, so the column that counts furthest from 1 wins, and between
    columns that count equally far the leftmost one wins, because question
    numbers sit in the left margin.
    """
    if candidates is None:
        candidates = digit_candidates(doc)
    if not candidates:
        return None
    counts = {}
    for (pno, y, x, number) in candidates:
        key = round(x * 2) / 2.0
        counts[key] = counts.get(key, 0) + 1
    scored = [(run_length(candidates, left), left) for left in counts]
    best = max(score for score, left in scored)
    if best < 2:
        # nothing counts up: fall back on the busiest column
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    # keep the columns that explain nearly as much as the best one
    floor = max(2, int(best * 0.6))
    return min(left for score, left in scored if score >= floor)


def find_question_starts(doc):
    """
    Where does each question begin?

    A question number is a bare 1-2 digit word sitting in the left margin,
    as the first word of its line, printed in the body font size. Numbers are
    matched in order (1, then 2, ...), so a stray digit inside a diagram or a
    table can never be mistaken for the next question.
    """
    candidates = digit_candidates(doc)
    left = number_column(doc, candidates)
    if left is None:
        left = left_margin(doc)
    starts = []
    expected = 1
    for (pno, y, x, number) in candidates:
        if not (left - 2 <= x <= left + 14):
            continue            # must be the first thing on its line
        if number == expected:
            starts.append(dict(page=pno, y=y, x=x, q=number))
            expected += 1
    if not starts:
        starts = find_question_headings(doc)
    return starts


def find_question_headings(doc):
    """
    Some papers print "Question 1" as a heading in the left margin instead of
    a bare number (English First Language does).  Only used when no bare
    question numbers were found, so it cannot change how other papers are cut.
    """
    starts = []
    expected = 1
    for pno in range(1, len(doc)):
        page = doc[pno]
        words = content_words(page)
        for w in words:
            if w[4].strip().lower() != "question" or w[0] > 130:
                continue
            same_line = [o for o in words
                         if o[0] > w[2] and abs(o[1] - w[1]) < 3]
            if not same_line:
                continue
            after = min(same_line, key=lambda o: o[0])
            text = after[4].strip()
            if not re.fullmatch(r"\d{1,2}", text):
                continue
            if int(text) != expected:
                continue
            starts.append(dict(page=pno, y=w[1], x=w[0], q=expected))
            expected += 1
    return starts


def banner_bands(page):
    """
    The pale band printed down a page edge, behind the margin-strip text.

    The text itself is covered word by word, but the band it sits on is a
    separate filled rectangle running the height of the page, and a crop edge
    that reaches into it leaves a grey sliver of the banner behind.
    """
    out = []
    height, width = page.rect.height, page.rect.width
    for drawing in page.get_drawings():
        fill = drawing.get("fill")
        if not fill or min(fill) <= 0.85:
            continue
        rect = drawing["rect"]
        if rect.height < 0.6 * height or rect.width > 0.25 * width:
            continue
        out.append(rect)
    return out


def horizontal_bounds(doc):
    """
    Left/right edges to crop to, one pair for each page width in the document.
    Papers mix portrait and landscape pages, so portrait pages get the portrait
    edges and landscape pages get their own - no page is ever cut short.
    """
    groups = {}
    for pno, page in enumerate(doc):
        if pno == 0:
            continue          # the cover is never cropped; its barcode and
                              # rules would drag the crop edge outwards
        key = round(page.rect.width)
        xs0, xs1 = groups.setdefault(key, ([], []))
        area = page.rect.width * page.rect.height
        for w in content_words(page):
            if 20 <= w[0] and w[2] <= page.rect.width - 20:
                xs0.append(w[0])
                xs1.append(w[2])
        for drawing in page.get_drawings():
            r = drawing["rect"]
            if r.y0 < TOP_LIMIT:
                continue
            if (r.width * r.height) > 0.8 * area:   # full-page background
                continue
            fill = drawing.get("fill")
            if fill and min(fill) > 0.85:           # pale shading, not content
                continue
            if r.x0 >= 20 and r.x1 <= page.rect.width - 20:
                xs0.append(r.x0)
                xs1.append(r.x1)
        for band in banner_bands(page):
            if band.x0 > page.rect.width / 2:      # right-hand banner
                xs1 = [x for x in xs1 if x <= band.x0]
            else:                                  # left-hand banner
                xs0 = [x for x in xs0 if x >= band.x1]
        try:
            images = page.get_image_info()
        except Exception:
            images = []
        for im in images:
            b = pymupdf.Rect(im["bbox"])
            if (b.width * b.height) > 0.8 * area:
                continue
            if b.y0 >= TOP_LIMIT and b.x0 >= 20 and b.x1 <= page.rect.width - 20:
                xs0.append(b.x0)
                xs1.append(b.x1)
    bounds = {}
    for key, (xs0, xs1) in groups.items():
        if xs0:
            bounds[key] = (max(15.0, min(xs0) - 6), min(key - 15.0, max(xs1) + 6))
        else:
            bounds[key] = (15.0, key - 15.0)
    return bounds


def content_top(page):
    """Highest y of real content on a page (skips the page-number band)."""
    ys = []
    for w in content_words(page):
        ys.append(w[1])
    area = page.rect.width * page.rect.height
    for drawing in page.get_drawings():
        r = drawing["rect"]
        if r.y0 >= TOP_LIMIT and (r.width * r.height) < 0.8 * area:
            ys.append(r.y0)
    try:
        for im in page.get_image_info():
            b = pymupdf.Rect(im["bbox"])
            if b.y0 >= TOP_LIMIT and (b.width * b.height) < 0.8 * area:
                ys.append(b.y0)
    except Exception:
        pass
    return max(TOP_LIMIT, (min(ys) - 4) if ys else 60.0)


def last_content_y(page, top):
    """Lowest y of real content on a page, below `top`."""
    limit = content_bottom(page)
    ys = []
    for w in content_words(page):
        if top < w[1] and w[3] <= limit:
            ys.append(w[3])
    area = page.rect.width * page.rect.height
    for drawing in page.get_drawings():
        r = drawing["rect"]
        if r.y0 > top and r.y1 <= limit and (r.width * r.height) < 0.8 * area:
            ys.append(r.y1)
    try:
        for im in page.get_image_info():
            b = pymupdf.Rect(im["bbox"])
            if b.y0 > top and b.y1 <= limit and (b.width * b.height) < 0.8 * area:
                ys.append(b.y1)
    except Exception:
        pass
    return max(ys) if ys else top + 40


# --------------------------------------------------------------------------
# Finding the questions
# --------------------------------------------------------------------------


def question_segments(doc, starts, index):
    """[(page, y_top, y_bottom)] for question starts[index]."""
    start = starts[index]
    nxt = starts[index + 1] if index + 1 < len(starts) else None
    return segments_between(doc, start, nxt)


def footer_line(page):
    """(top, bottom) of the copyright line printed in the bottom margin."""
    words = [w for w in page.get_text("words") if w[4].startswith("©")]
    if not words:
        return None
    return min(w[1] for w in words) - 2, max(w[3] for w in words) + 3


def footer_words(page):
    """
    The words of the copyright line, starting at the copyright sign.

    The paper code sits on the same line as a word of its own, and some papers
    print "Turn over" there too, so the line is walked from the sign and stops
    at the first code or at a gap.
    """
    line = footer_line(page)
    if not line:
        return []
    words = [w for w in page.get_text("words") if line[0] <= w[1] <= line[1]]
    start = next((i for i, w in enumerate(words) if w[4].startswith("©")), None)
    if start is None:
        return []
    chosen = [words[start]]
    for word in words[start + 1:]:
        if looks_like_code(word[4]) or word[0] - chosen[-1][2] > 12:
            break
        chosen.append(word)
    return chosen


def footer_box(page):
    """Rect around the copyright line only, leaving the paper code out."""
    chosen = footer_words(page)
    if not chosen:
        return None
    box = pymupdf.Rect(chosen[0][:4])
    for word in chosen[1:]:
        box |= pymupdf.Rect(word[:4])
    return pymupdf.Rect(box.x0 - 1, box.y0 - 1, box.x1 + 1, box.y1 + 1)


def is_band_word(text):
    """Is this word one that names the paper, the sitting or the copyright?"""
    text = (text or "").strip()
    if not text:
        return False
    return (text.startswith("\u00a9") or looks_like_code(text)
            or bool(re.fullmatch(r"\*?\d{8,}\*?", text)))


def footer_band_rects(page):
    """Everything the paper prints in its bottom band: the copyright line,
    the barcode digits and the paper code.  None of it belongs in a pack."""
    rects = []
    floor = page.rect.height * 0.78
    for word in page.get_text("words"):
        text = word[4].strip()
        if not text or word[1] < floor:
            continue
        if is_band_word(text):
            rects.append(pymupdf.Rect(word[:4]))
    return rects


def footer_band_top(page):
    """The y where the bottom band begins, or None when the page has none."""
    rects = footer_band_rects(page)
    if not rects:
        return None
    return min(rect.y0 for rect in rects) - 2.0


ROMAN_LABELS = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x")


def pack_labels(specs):
    """
    The pack's own numbering, in the order the paper prints the questions.

    A whole question or a section (a, b, c ...) starts a new number.  A branch
    (i, ii, iii ...) belongs to the section it was cut from: inside the same
    original question it keeps that section's letter, and a branch taken from
    another question hangs under the last section this paper printed, its roman
    carrying on from there.  Nothing is carried over from the source paper.
    """
    out = {}
    number = 0
    group = None            # the original question this paper is inside
    letters = {}            # its part letters, as printed here
    romans = {}             # new letter -> {source roman: new roman}
    last_letter = None      # the section a branch from elsewhere hangs under

    def fresh(key):
        """A new number, with nothing carried over from the one before it."""
        nonlocal number, group, letters, romans, last_letter
        number += 1
        group = key
        letters, romans = {}, {}
        last_letter = None

    for spec in specs:
        paper = (spec.get("subject"), spec.get("paper"),
                 spec.get("session"), spec.get("year"))
        for item in spec.get("questions") or []:
            q, part = item
            key = (paper, q)
            slot = (id(spec), q, part)
            if part is None:
                fresh(key)
                out[slot] = str(number)
                continue
            letter, roman = split_part(part)
            if roman is None:
                # a section: its own question, and it is (a) of it
                fresh(key)
                letters[letter] = "a"
                romans["a"] = {}
                last_letter = "a"
                out[slot] = "%d(a)" % number
                continue
            if key != group and last_letter is None:
                # a branch with nothing to hang under starts its own question
                fresh(key)
                letters[letter] = "a"
                romans["a"] = {}
                last_letter = "a"
                new_letter = "a"
            elif key != group:
                # from another question: under the last section printed
                new_letter = last_letter
            else:
                if letter not in letters:
                    letters[letter] = chr(ord("a") + len(letters))
                    romans[letters[letter]] = {}
                new_letter = letters[letter]
                last_letter = new_letter
            seen = romans.setdefault(new_letter, {})
            if roman not in seen:
                seen[roman] = (ROMAN_LABELS[len(seen)]
                               if len(seen) < len(ROMAN_LABELS) else roman)
            out[slot] = "%d(%s)(%s)" % (number, new_letter, seen[roman])
    return out


LABEL_TOKEN = re.compile(r"^(?:\d{1,2}|\([a-z]\)|\([ivx]+\))$")


def draw_item_label(block, label, mode="branch"):
    """Write the pack's number at the head of one cropped question.

    A part cut on its own carries no number at all, and a whole question still
    carries the paper's old one, so the old marks are cleared first:

    * whole   - only the number is replaced, in the place the number was, so
                the paper's own "(a)" stays where it is;
    * section - the number and the section letter go, the branches under it
                keep their own (i), (ii) ... ;
    * branch  - the old number, letter and branch number all go, and the pack's
                label takes their place in the margin.
    """
    if not label or block is None or len(block) == 0:
        return False
    page = block[0]
    words = [w for w in page.get_text("words") if w[4].strip()]
    if not words:
        return False
    top = min(w[1] for w in words)
    line = sorted((w for w in words if abs(w[1] - top) < 3.5), key=lambda w: w[0])
    if mode == "whole":
        number_word = next((w for w in line
                            if re.fullmatch(r"\d{1,2}", w[4].strip())), None)
        if number_word is not None:
            size = max(6.5, min(10.5, (number_word[3] - number_word[1]) * 0.95))
            page.draw_rect(pymupdf.Rect(number_word[0] - 2.0, number_word[1] - 2.0,
                                        number_word[2] + 2.0, number_word[3] + 2.0),
                           color=None, fill=(1, 1, 1), overlay=True)
            page.insert_text((number_word[0], number_word[3] - 2.5), label,
                             fontname="hebo", fontsize=size, color=(0, 0, 0))
            return True
    start = None
    for word in line:
        token = word[4].strip()
        if (mode == "section" and re.fullmatch(r"\([ivx]+\)", token)
                and word[0] < 120):
            start = word          # the first branch keeps its own (i)
            break
        if LABEL_TOKEN.match(token) and word[0] < 120:
            continue
        start = word
        break
    if start is None:
        return False
    text_x = start[0]
    baseline = start[3] - 2.5
    size = max(6.5, min(10.0, (start[3] - start[1]) * 0.95))
    page.draw_rect(pymupdf.Rect(0, top - 2.0, text_x - 3.0, start[3] + 2.0),
                   color=None, fill=(1, 1, 1), overlay=True)
    width = pymupdf.get_text_length(label, fontname="hebo", fontsize=size)
    room = text_x - 12.0
    while width > room and size > 6.0:
        size -= 0.5
        width = pymupdf.get_text_length(label, fontname="hebo", fontsize=size)
    page.insert_text((max(1.5, text_x - 9.0 - width), baseline), label,
                     fontname="hebo", fontsize=size, color=(0, 0, 0))
    return True


def redraw_ms_label(block, old, new):
    """Put the pack's number on the mark-scheme rows that carried the old one.

    A block cut for a section holds a row per branch - "3(a)(i)", "3(a)(ii)" -
    so the old number is a prefix to replace, not a whole word: the row keeps
    its own branch number and takes the section the pack gave it.
    """
    if not old or not new or old == new or block is None or len(block) == 0:
        return False
    changed = False
    for page in block:
        for word in page.get_text("words"):
            text = word[4].strip()
            if word[0] > 70 or not text.startswith(old):
                continue
            rest = text[len(old):]
            if rest and not rest.startswith("("):
                continue
            page.draw_rect(pymupdf.Rect(word[0] - 1.0, word[1] - 1.5,
                                        word[2] + 1.0, word[3] + 1.5),
                           color=None, fill=(1, 1, 1), overlay=True)
            page.insert_text((word[0], word[3] - 2.0), new + rest, fontname="helv",
                             fontsize=max(6.5, (word[3] - word[1]) * 0.95),
                             color=(0, 0, 0))
            changed = True
    return changed


def page_number_style(page):
    """
    The paper's own page number in the header: (centre x, baseline, size, colour).

    Cambridge prints a bare digit centred at the top of every page but the
    cover, so that slot and its type are what the pack's numbers copy.  Read
    off the source page rather than assumed, because it moves a little between
    years.  None when the page prints no such digit.
    """
    middle = page.rect.width / 2.0
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                text = span["text"].strip()
                if not text or not text.isdigit() or len(text) > 3:
                    continue
                box = span["bbox"]
                if box[3] > 60.0:            # not in the header band
                    continue
                if abs((box[0] + box[2]) / 2.0 - middle) > 15.0:
                    continue
                if not 8.0 <= span["size"] <= 14.0:
                    continue
                value = span["color"]
                colour = (((value >> 16) & 255) / 255.0,
                          ((value >> 8) & 255) / 255.0,
                          (value & 255) / 255.0)
                return ((box[0] + box[2]) / 2.0, span["origin"][1],
                        span["size"], colour)
    return None


def paper_number_style(doc):
    """
    The header number style of a paper, from its first body page.

    The cover is skipped: it prints no page number, and its corner references
    are not the slot to copy.
    """
    if doc is None:
        return None
    order = list(range(1, len(doc))) + ([0] if len(doc) else [])
    for pno in order:
        style = page_number_style(doc[pno])
        if style is not None:
            return style
    return None


def turn_over_style(page):
    """
    How the source prints "[Turn over": (right edge x, baseline, size, colour, text).

    Read off the source page so the pack's own marker lands in the same corner,
    at the same weight and size.  None when the page carries none.
    """
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if "urn over" not in span["text"]:
                    continue
                if span["bbox"][1] < page.rect.height - 100:
                    continue
                value = span["color"]
                colour = (((value >> 16) & 255) / 255.0,
                          ((value >> 8) & 255) / 255.0,
                          (value & 255) / 255.0)
                return (span["bbox"][2], span["origin"][1], span["size"],
                        colour, span["text"].strip())
    return None


def paper_turn_over_style(doc):
    """The "[Turn over" style of a document, from the first page that prints one."""
    if doc is None:
        return None
    order = list(range(1, len(doc))) + ([0] if len(doc) else [])
    for pno in order:
        style = turn_over_style(doc[pno])
        if style is not None:
            return style
    return None


def page_has_body(page):
    """Does this page carry question text, rather than a blank-page marker?"""
    words = [w[4].strip().lower() for w in content_words(page)]
    if not words:
        return False
    joined = " ".join(words)
    return not ("blank page" in joined or "additional page" in joined)


def segments_between(doc, start, nxt):
    """[(page, y_top, y_bottom)] from `start` up to (not including) `nxt`."""
    p0 = start["page"]
    top0 = max(start["y"] - 4, content_top(doc[p0]))
    segments = []
    if nxt is None:
        # The last question of a paper runs to the end of the paper.
        last_page = p0
        for pno in range(p0 + 1, len(doc)):
            if page_has_body(doc[pno]):
                last_page = pno
        bottom = min(content_bottom(doc[p0]), last_content_y(doc[p0], top0) + 12)
        segments.append((p0, top0, bottom))
        for pno in range(p0 + 1, last_page + 1):
            top = content_top(doc[pno])
            bottom = min(content_bottom(doc[pno]),
                         last_content_y(doc[pno], top) + 12)
            segments.append((pno, top, bottom))
    elif nxt["page"] == p0:
        segments.append((p0, top0, nxt["y"] - GAP))
    else:
        segments.append((p0, top0, min(content_bottom(doc[p0]), last_content_y(doc[p0], top0) + 12)))
        for p in range(p0 + 1, nxt["page"]):
            segments.append((p, content_top(doc[p]), min(content_bottom(doc[p]),
                                                         last_content_y(doc[p], content_top(doc[p])) + 12)))
        # keep the page that carries the next question only if something of
        # this question is actually printed above it - and only if that is
        # more than a couple of lines, otherwise it is the next question's
        # lead-in and belongs at the top of the next question instead
        top_of_next = content_top(doc[nxt["page"]])
        if nxt["y"] - GAP - top_of_next > MIN_TAIL:
            segments.append((nxt["page"], top_of_next, nxt["y"] - GAP))
    # drop slivers that carry nothing
    return [s for s in segments if s[2] - s[1] > 12]


PART_LABEL = re.compile(r"^\(([a-z])\)$")


def find_parts(doc, starts):
    """
    {question: [(letter, page, y), ...]} for questions that are cleanly split
    into (a), (b), (c) ...

    Only the shallowest indent inside a question counts, so (i), (ii) stay
    with their (a).  A question is only offered split when its labels run from
    (a) upwards with no gaps and sit in one column; anything else is left as a
    whole question rather than guessed at.
    """
    out = {}
    for index, start in enumerate(starts):
        nxt = starts[index + 1] if index + 1 < len(starts) else None
        lo_page, lo_y = start["page"], start["y"] - 4
        hi_page, hi_y = ((nxt["page"], nxt["y"]) if nxt
                         else (len(doc) - 1, 1e9))
        labels = []
        for pno in range(lo_page, min(hi_page, len(doc) - 1) + 1):
            for word in content_words(doc[pno]):
                match = PART_LABEL.match(word[4].strip())
                if not match:
                    continue
                if not (55 <= word[0] <= 130):
                    continue
                y = word[1]
                if pno == lo_page and y < lo_y:
                    continue
                if pno == hi_page and y >= hi_y:
                    continue
                labels.append((pno, y, word[0], match.group(1)))
        labels.sort()
        if len(labels) < 2:
            continue
        column = min(item[2] for item in labels)
        shallow = [item for item in labels if item[2] <= column + 10]
        expected = 0
        clean = []
        for pno, y, x, letter in shallow:
            if ord(letter) - ord("a") != expected:
                clean = []
                break
            clean.append((letter, pno, y))
            expected += 1
        if len(clean) >= 2:
            out[start["q"]] = clean
    return out


NUMBER_OR_PART = re.compile(r"^(\d{1,2}|\([a-z]\))$")


def find_subparts(doc, starts, parts):
    """
    {question: {part letter: [(roman, page, y), ...]}} for sub-parts that read
    cleanly.

    The trap here is a "(ii)" printed inside a sentence, so a label is only
    accepted when it stands at the start of its line - nothing but a question
    number or a part label may sit to its left - when the labels share one
    column, and when they run i, ii, iii ... from the top of the part.  A part
    that does not pass is simply left whole.
    """
    out = {}
    for index, start in enumerate(starts):
        labels = parts.get(start["q"])
        if not labels:
            continue
        following = starts[index + 1] if index + 1 < len(starts) else None
        for position, (letter, pno, y) in enumerate(labels):
            if position + 1 < len(labels):
                hi_page, hi_y = labels[position + 1][1], labels[position + 1][2]
            elif following:
                hi_page, hi_y = following["page"], following["y"]
            else:
                hi_page, hi_y = len(doc) - 1, 1e9
            found = []
            for page_no in range(pno, min(hi_page, len(doc) - 1) + 1):
                words = content_words(doc[page_no])
                for word in words:
                    match = SUB_LABEL.match(word[4].strip())
                    if not match:
                        continue
                    if not (70 <= word[0] <= 190):
                        continue
                    if page_no == pno and word[1] < y - 2:
                        continue
                    if page_no == hi_page and word[1] >= hi_y:
                        continue
                    before = [w for w in words
                              if abs(w[3] - word[3]) < 3 and w[2] < word[0] - 1]
                    if any(not NUMBER_OR_PART.match(w[4].strip()) for w in before):
                        continue           # something printed to its left: body text
                    found.append((match.group(1), page_no, word[1], word[2]))
            if len(found) < 2:
                continue
            found.sort(key=lambda item: (item[1], item[2]))
            edge = max(item[3] for item in found)
            tight = [item for item in found if item[3] >= edge - 6]
            expected = 0
            clean = []
            for roman, page_no, line_y, _ in tight:
                if roman != ROMANS[expected]:
                    clean = []
                    break
                clean.append((roman, page_no, line_y))
                expected += 1
            if len(clean) >= 2:
                out.setdefault(start["q"], {})[letter] = clean
    return out


def segments_for_item(doc, starts, parts, q, part, subs=None):
    """Where one selection - a whole question or one of its parts - begins and ends."""
    index = next((i for i, s in enumerate(starts) if s["q"] == q), None)
    if index is None:
        return []
    start = starts[index]
    next_question = starts[index + 1] if index + 1 < len(starts) else None
    if part is None:
        return segments_between(doc, start, next_question)
    labels = parts.get(q) or []
    letters = [item[0] for item in labels]
    letter, roman = split_part(part)
    if letter not in letters:
        return []
    position = letters.index(letter)
    if position + 1 < len(labels):
        part_ends = {"page": labels[position + 1][1], "y": labels[position + 1][2]}
    else:
        part_ends = next_question
    if roman:
        found = ((subs or {}).get(q) or {}).get(letter) or []
        romans = [item[0] for item in found]
        if roman not in romans:
            return []
        at = romans.index(roman)
        begins = {"page": found[at][1], "y": found[at][2]}
        if at + 1 < len(found):
            ends = {"page": found[at + 1][1], "y": found[at + 1][2]}
        else:
            ends = part_ends
        return segments_between(doc, begins, ends)
    begins = {"page": labels[position][1], "y": labels[position][2]}
    ends = part_ends
    return segments_between(doc, begins, ends)


def ms_part_labels(rows):
    """{question: {part letters}} taken from the mark scheme's own row labels."""
    out = {}
    for row in rows:
        match = re.fullmatch(r"(\d{1,2})\(([a-z])\)(?:\([a-z0-9]+\))*",
                             row.get("label") or "")
        if match:
            out.setdefault(int(match.group(1)), set()).add(match.group(2))
    return out


def margin_strips(page):
    """
    The printed strip along the edge of the paper ("DO NOT WRITE IN THIS
    MARGIN" and the like).  It is never part of a question, so a crop that
    happens to reach it gets it covered over.
    """
    width = page.rect.width
    strips = []
    for word in page.get_text("words"):
        box = pymupdf.Rect(word[:4])
        tall_and_narrow = box.height > 18 and box.width < 22
        at_edge = box.x0 > width - 34 or box.x1 < 34
        if tall_and_narrow and at_edge:
            strips.append(box)
    return strips


PAPER_CODE = re.compile(r"^\d{4}\s*(?:/\s*[A-Z0-9]{1,3}){2,4}$")
ALT_CODE = re.compile(r"^\d{2}_\d{4}_\d{2}_\d{4}_[\d.]+$")


def looks_like_code(word):
    """A paper code printed beside the copyright line, in any of its forms."""
    text = (word or "").strip()
    return bool(PAPER_CODE.match(text) or ALT_CODE.match(text))


def code_words(page):
    """
    Rects of the paper code printed beside the copyright line.

    Only the footer band is searched: the code is covered so the copyright
    line can be kept without it, and nothing in the body is ever touched.
    """
    floor = content_bottom(page)
    return [pymupdf.Rect(w[:4]) for w in page.get_text("words")
            if w[1] >= floor - 2 and PAPER_CODE.match(w[4].strip())]


def bottom_marks(page, clip):
    """
    The page's corner brackets, when a crop ends on the copyright line.

    The brackets sit just under it, so keeping the copyright line cuts their
    tops off and leaves two black stubs at the bottom corners.  They are not
    part of the question, so they are painted out.
    """
    out = []
    for drawing in page.get_drawings():
        if drawing.get("fill"):
            continue
        rect = drawing["rect"]
        if rect.height > 45 or rect.width > 30:
            continue
        if clip.y1 - 14 <= rect.y0 <= clip.y1 + 2:
            out.append(rect)
    return out


def clip_content_extent(page, clip, furniture):
    """
    (top, bottom) of what is really drawn inside this clip.

    Page furniture - the paper code, the edge banner, the corner marks - is
    ignored, so a crop can be pulled in to the question itself instead of
    keeping whatever blank space the paper left below it.
    """
    def usable(rect):
        if rect.y1 < clip.y0 + 0.5 or rect.y0 > clip.y1 - 0.5:
            return False
        for piece in furniture:
            if rect.intersects(piece):
                return False
        return True

    spans = []
    for word in page.get_text("words"):
        rect = pymupdf.Rect(word[:4])
        if usable(rect):
            spans.append((rect.y0, rect.y1))
    for drawing in page.get_drawings():
        rect = drawing["rect"]
        if usable(rect):
            spans.append((rect.y0, rect.y1))
    for info in page.get_images(full=True):
        try:
            rect = page.get_image_bbox(info)
        except Exception:
            continue
        if usable(rect):
            spans.append((rect.y0, rect.y1))
    if not spans:
        return None
    return min(a for a, b in spans), max(b for a, b in spans)


STRONG_END_MATTER = re.compile(
    r"the periodic table of elements|data sheet|blank page", re.I)
WEAK_END_MATTER = re.compile(
    r"permission to reproduce items|additional page", re.I)


def page_is_end_matter(page):
    """
    Is this page the paper's closing matter rather than a question?

    The last question's crop runs to the end of the paper, which can drag in a
    blank page, the copyright notice and a periodic table.  A table or a data
    sheet is closing matter wherever it sits; the copyright notice only counts
    when there is nothing above it, so a last page that still carries answer
    lines is kept.
    """
    text = " ".join(page.get_text().split())
    if STRONG_END_MATTER.search(text):
        return True
    marker_y = None
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            line_text = "".join(span["text"] for span in line["spans"])
            if WEAK_END_MATTER.search(line_text):
                marker_y = line["bbox"][1]
                break
        if marker_y is not None:
            break
    if marker_y is None:
        return False
    above = page.get_textbox(pymupdf.Rect(0, 0, page.rect.width, marker_y - 2)) or ""
    above = " ".join(above.split())
    above = re.sub(r"^\d{1,3}\s*", "", above)
    above = re.sub(r"©\s*UCLES\s*\d{4}", "", above)
    above = re.sub(r"\b\d{4}/\d{2}\b", "", above)
    above = re.sub(r"\b\d{2}_\d{4}_\d{2}_\d{4}_[\d.]+\b", "", above)
    above = " ".join(above.split())
    return len(above) < 40


def trim_end_matter(doc, segments):
    """Drop trailing closing pages from a question's segments."""
    out = list(segments)
    while len(out) > 1 and page_is_end_matter(doc[out[-1][0]]):
        out.pop()
    return out


def crop_question(doc, segments, bounds):
    """A small PDF holding just this question's pages."""
    out = pymupdf.open()
    for (pno, ya, yb) in segments:
        page = doc[pno]
        left, right = bounds.get(round(page.rect.width), (15.0, page.rect.width - 15))
        x0 = max(0.0, min(left, page.rect.width - 1))
        x1 = min(page.rect.width, max(right, x0 + 10))
        clip = pymupdf.Rect(x0, ya, x1, yb)
        band = footer_band_top(page)
        if band is not None and clip.y1 > band:
            # the bottom band names the paper and the sitting: stop above it,
            # but a line that straddles the cut ("Turn over" sits on the same
            # baseline) is kept whole rather than sliced in half
            bottom = band
            for word in page.get_text("words"):
                if (word[1] < band - 1.0 and word[3] > band
                        and not is_band_word(word[4])):
                    bottom = max(bottom, word[3] + 1.5)
            clip.y1 = max(clip.y0 + 8.0, min(clip.y1, bottom))
        furniture = (margin_strips(page) + code_words(page) + banner_bands(page)
                     + footer_band_rects(page))
        extent = clip_content_extent(page, clip, furniture)
        if extent:
            top = max(clip.y0, extent[0] - CROP_PAD)
            bottom = min(clip.y1, extent[1] + CROP_PAD)
            if bottom - top >= 8.0:
                clip = pymupdf.Rect(clip.x0, top, clip.x1, bottom)
        new_page = out.new_page(width=clip.width, height=clip.height)
        new_page.show_pdf_page(new_page.rect, doc, pno, clip=clip)
        for strip in furniture:
            if strip.width <= 0 or strip.height <= 0:
                # a bare line has no area, and an empty rect never intersects
                strip = pymupdf.Rect(strip.x0 - 1.5, strip.y0 - 1.5,
                                     strip.x1 + 1.5, strip.y1 + 1.5)
            if not strip.intersects(clip):
                continue
            cover = pymupdf.Rect(strip.x0 - clip.x0 - 1, strip.y0 - clip.y0 - 1,
                                 strip.x1 - clip.x0 + 1, strip.y1 - clip.y0 + 1)
            cover &= new_page.rect
            if cover.width > 0 and cover.height > 0:
                new_page.draw_rect(cover, color=None, fill=(1, 1, 1), overlay=True)
    return out


# --------------------------------------------------------------------------
# Finding the mark scheme rows
# --------------------------------------------------------------------------
def ms_has_table_header(page):
    words = [(w[4].strip().lower(), w[1]) for w in page.get_text("words") if w[1] < 140]
    texts = [t for t, _ in words]
    return ("question" in texts) and ("answer" in texts) and ("marks" in texts)


def ms_header_y(page):
    for w in page.get_text("words"):
        if w[1] < 140 and w[4].strip().lower() == "question":
            return w[1]
    return None


def ms_content_top(page):
    """Top of the answer rows, ignoring the repeated Question/Answer/Marks header."""
    hy = ms_header_y(page)
    if hy is None:
        return content_top(page)
    ys = [w[1] for w in content_words(page) if w[1] > hy + 14]
    return (min(ys) - 4) if ys else content_bottom(page) - 20


def header_positions(page):
    """Every y where a Question/Answer/Marks header row starts on this page."""
    return sorted(w[1] for w in page.get_text("words")
                  if w[4].strip().lower() == "question" and w[1] < page.rect.height - 40)


def ms_rows(doc, left):
    """[{page, y, q}] - one entry per mark-scheme row that starts a question or part."""
    rows = []
    pattern = re.compile(r"^(\d{1,2})(\([a-z0-9]+\))*$")
    for pno in range(1, len(doc)):
        page = doc[pno]
        if not ms_has_table_header(page):
            continue
        for w in page.get_text("words"):
            text = w[4].strip()
            m = pattern.match(text)
            if not m:
                continue
            if not (left - 3 <= w[0] <= left + 55):
                continue
            if w[1] < 60:
                continue
            rows.append(dict(page=pno, y=w[1], q=int(m.group(1)), label=text))
    rows.sort(key=lambda r: (r["page"], r["y"]))
    return rows


# Cambridge removes some pictures from published papers for copyright and
# prints a box in their place.  A question with one of those cannot be answered,
# so the pack leaves the whole numbered question out and says so.
REMOVED_NOTICE = re.compile(r"content\s+removed\s+due\s+to\s+copyright", re.I)


def has_removed_figure(doc, segments):
    """True when Cambridge's 'content removed' box falls inside this question."""
    for pno, top, bottom in segments:
        page = doc[pno]
        text = page.get_textbox(pymupdf.Rect(0, top, page.rect.width, bottom)) or ""
        if REMOVED_NOTICE.search(text):
            return True
    return False


def ms_block_segments(doc, rows, q_first, q_last):
    """[(page, y_top, y_bottom)] covering questions q_first..q_last in the mark scheme."""
    firsts = [i for i, r in enumerate(rows) if r["q"] == q_first]
    lasts = [i for i, r in enumerate(rows) if r["q"] == q_last]
    if not firsts or not lasts:
        return None
    i0 = firsts[0]
    i1 = max(i for i in lasts if i >= i0)
    return ms_segments_for_rows(doc, rows, i0, i1)


def table_lines(page):
    """Every horizontal rule on the page, top to bottom."""
    ys = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) < 0.6 and abs(p1.x - p2.x) > 40:
                    ys.append(p1.y)
            elif item[0] == "re":
                rect = item[1]
                if rect.width > 40:
                    ys.extend([rect.y0, rect.y1])
    return sorted(ys)


def row_edges(page, label_y, next_y):
    """
    The rule above and below the table row whose label sits at label_y.

    Cutting at the label instead would either slice the row's own border off
    or, worse, drag in the top edge of the row below - which is how a sliver
    of the question he did not choose ended up in the mark scheme.
    """
    lines = table_lines(page)
    above = [y for y in lines if y <= label_y + 0.5 and label_y - y <= 14]
    below = [y for y in lines
             if y >= label_y + 2 and (next_y is None or y < next_y - 1)]
    if not above or not below:
        return None
    top, bottom = max(above), min(below)
    if bottom - top < 8:
        return None
    return top, bottom


def ms_segments_for_rows(doc, rows, i0, i1):
    """[(page, y_top, y_bottom)] covering mark-scheme rows i0..i1."""
    start = rows[i0]
    nxt = rows[i1 + 1] if i1 + 1 < len(rows) else None
    # The row above belongs to another entry: reaching 12pt back would catch
    # the bottom edge of its cell and show a sliver of a question that was
    # not chosen.  Close rows get a small pad instead.
    pad = 12
    if i0 > 0:
        previous = rows[i0 - 1]
        if (previous["page"] == start["page"]
                and 0 < start["y"] - previous["y"] < 60):
            pad = 5
    top = max(start["y"] - pad, TOP_LIMIT)
    bottom_edge = None
    same_page = nxt is None or nxt["page"] == start["page"]
    if same_page:
        edges = row_edges(doc[start["page"]], start["y"],
                          nxt["y"] if nxt else None)
        if edges:
            top = max(edges[0] - 1, TOP_LIMIT)
            bottom_edge = edges[1]
    header = ms_header_y(doc[start["page"]])
    if header is not None and 0 < (start["y"] - header) < 70:
        top = max(header - 12, TOP_LIMIT)
    segments = []
    if nxt is None:
        bottom = min(content_bottom(doc[start["page"]]),
                     last_content_y(doc[start["page"]], top) + 12)
        if bottom_edge:
            bottom = min(bottom, bottom_edge + 1)
        segments.append((start["page"], top, bottom))
    elif nxt["page"] == start["page"]:
        bottom = bottom_edge + 1 if bottom_edge else nxt["y"] - 3
        segments.append((start["page"], top, bottom))
    else:
        segments.append((start["page"], top, min(content_bottom(doc[start["page"]]),
                                                    last_content_y(doc[start["page"]], top) + 12)))
        for p in range(start["page"] + 1, nxt["page"]):
            segments.append((p, ms_content_top(doc[p]), min(content_bottom(doc[p]),
                                                             last_content_y(doc[p], ms_content_top(doc[p])) + 12)))
        if nxt["y"] > ms_content_top(doc[nxt["page"]]) + 30:
            segments.append((nxt["page"], ms_content_top(doc[nxt["page"]]), nxt["y"] - 3))
    # never run into the next table's repeated Question/Answer/Marks header
    first_row_y = start["y"]
    capped = []
    for (p, ya, yb) in segments:
        for hy in header_positions(doc[p]):
            if first_row_y + 5 < hy < yb:
                yb = min(yb, hy - 8)
        capped.append((p, ya, yb))
    segments = capped
    return [s for s in segments if s[2] - s[1] > 12]


# --------------------------------------------------------------------------
# Building the PDFs
# --------------------------------------------------------------------------
def draw_band(page, width, title, sub=None, height=H_FIRST):
    page.draw_rect(pymupdf.Rect(0, 0, width, height), color=None,
                   fill=BAND_FILL, overlay=True)
    page.insert_text((12, 17), title, fontname="hebo", fontsize=10.5,
                     color=(0, 0, 0))
    if sub:
        page.insert_text((12, 32), sub, fontname="helv", fontsize=7.5,
                         color=(0.25, 0.25, 0.25))
    page.draw_line(pymupdf.Point(0, height), pymupdf.Point(width, height),
                   color=(0.5, 0.5, 0.5), width=0.8)


# --------------------------------------------------------------------------
# A4 layout for the questions PDF
# --------------------------------------------------------------------------
# A4 in points, exactly: 210mm x 297mm.  Every page of every PDF this script
# writes is made at this size - a rounded 595x842 in one code path and
# 595.28x841.89 in another gave one file two page sizes a fifth of a point
# apart, which prints badly and looks broken to anything that checks.
A4_WIDTH = 595.276
A4_HEIGHT = 841.89
PAGE_MARGIN_X = 22.0
PAGE_MARGIN_TOP = 58.0      # clear of the header page number (bottom 51.4)
PAGE_MARGIN_BOTTOM = 20.0
COPYRIGHT_LINE = "Questions \u00a9 UCLES - reproduced for classroom use."
BETWEEN_QUESTIONS = 16.0        # one blank line between two questions
CROP_PAD = 3.0                  # breathing room kept around a trimmed crop
MCQ_GAP = 9.0                   # between two multiple-choice questions
BOTTOM_KEEP = 85.0              # ~3 cm kept clear at the foot of a page


class A4Pages:
    """
    Cropped question pages laid out on A4: one under the other, left aligned,
    a blank line between them, and a new page when the next one does not fit.
    Nothing is scaled unless a crop is wider or taller than the page itself.
    """

    def __init__(self, doc):
        self.doc = doc
        self.page = None
        self.y = 0.0
        self.width = A4_WIDTH - 2 * PAGE_MARGIN_X
        self.height = A4_HEIGHT - PAGE_MARGIN_TOP - PAGE_MARGIN_BOTTOM
        # Footer code style for the pages about to be laid out, and one entry
        # per page already laid out, so the page numbers can match the paper.
        self.style = None
        self.styles = []
        self.gap = BETWEEN_QUESTIONS

    def drawn(self, block, index):
        """How big a cropped page will be once it is fitted to this page."""
        width, height = block[index].rect.width, block[index].rect.height
        scale = min(1.0, self.width / width, self.height / height)
        return width * scale, height * scale

    def new_page(self):
        """Start a fresh A4 page, noting the style its number will be set in."""
        self.page = self.doc.new_page(width=A4_WIDTH, height=A4_HEIGHT)
        self.styles.append(self.style)
        self.y = PAGE_MARGIN_TOP
        return self.page

    def ensure(self, height):
        """Start a new page unless `height` still fits on this one."""
        if self.page is None or self.y + height > A4_HEIGHT - PAGE_MARGIN_BOTTOM:
            self.new_page()

    def add_band(self, title, sub=None, height=26.0):
        """A grey label band, kept on the same page as what follows it."""
        self.ensure(height + 4)
        rect = pymupdf.Rect(PAGE_MARGIN_X, self.y,
                            PAGE_MARGIN_X + self.width, self.y + height)
        self.page.draw_rect(rect, color=None, fill=BAND_FILL, overlay=True)
        self.page.insert_text((PAGE_MARGIN_X + 6, self.y + 12), title,
                              fontname="hebo", fontsize=9.5, color=(0, 0, 0))
        if sub:
            self.page.insert_text((PAGE_MARGIN_X + 6, self.y + 22), sub,
                                  fontname="helv", fontsize=7, color=(0.25, 0.25, 0.25))
        self.page.draw_line(pymupdf.Point(PAGE_MARGIN_X, self.y + height),
                            pymupdf.Point(PAGE_MARGIN_X + self.width, self.y + height),
                            color=(0.5, 0.5, 0.5), width=0.8)
        self.y += height + 6

    def add(self, block, index, top_gap=None):
        """
        Place one cropped page. Returns the 1-based page it landed on.

        `top_gap` is where the crop began on its own source page.  When the
        crop starts a fresh page and the question started at the top of its
        source page, that same gap is used here, so the question sits as far
        from the top edge as the paper had it.
        """
        source = block[index]
        draw_width, draw_height = self.drawn(block, index)
        fresh = (self.page is None
                 or self.y + draw_height > A4_HEIGHT - PAGE_MARGIN_BOTTOM)
        self.ensure(draw_height)
        if fresh and top_gap:
            self.y = max(PAGE_MARGIN_TOP,
                         min(top_gap, A4_HEIGHT - PAGE_MARGIN_BOTTOM - draw_height))
        rect = pymupdf.Rect(PAGE_MARGIN_X, self.y,
                            PAGE_MARGIN_X + draw_width, self.y + draw_height)
        self.page.show_pdf_page(rect, block, index)
        self.y += draw_height + self.gap
        return self.page.number + 1


    def add_question(self, block, top_gap=None):
        """Place a whole question, keeping its pieces together.

        If the complete question (stem, diagram and options) fits in the
        space left while keeping ~3 cm clear at the foot of the page, it
        stays here; otherwise the whole question moves to the next page.
        A question taller than one page is placed piece by piece.
        """
        heights = [self.drawn(block, i)[1] for i in range(len(block))]
        total = sum(heights) + self.gap * max(0, len(heights) - 1)
        limit = A4_HEIGHT - PAGE_MARGIN_BOTTOM
        if (self.page is not None and self.y > PAGE_MARGIN_TOP
                and total <= self.height
                and self.y + total + BOTTOM_KEEP > limit):
            self.new_page()
            top_gap = None
        first = None
        for index in range(len(block)):
            placed = self.add(block, index, top_gap if index == 0 else None)
            if first is None:
                first = placed
        return first


def add_block(out, block_doc, title, sub):
    """Copy a cropped block into `out`, adding a header band to every page."""
    for i in range(len(block_doc)):
        src = block_doc[i]
        w, h = src.rect.width, src.rect.height
        band = H_FIRST if i == 0 else H_CONT
        page = out.new_page(width=w, height=h + band)
        draw_band(page, w, title if i == 0 else title + "   (continued)",
                  sub if i == 0 else None, band)
        page.show_pdf_page(pymupdf.Rect(0, band, w, band + h), block_doc, i)
    return len(block_doc)


def logo_rect(page):
    """
    Where the Cambridge emblem and wordmark sit on the paper's cover.

    Found rather than assumed: the covers place it differently from year to
    year, and it is drawn as vector paths, so there is no image to pull out.
    The corner brackets and the pale banner down the page edges are not part
    of it and are skipped.
    """
    width = page.rect.width
    boxes = []
    for drawing in page.get_drawings():
        rect = drawing["rect"]
        fill = drawing.get("fill")
        if fill and min(fill) > 0.85:
            continue                        # pale banner or shading
        if rect.y1 > 80 or rect.y0 < 8:
            continue                        # not the top band
        if rect.x1 < 45 or rect.x0 > width - 45:
            continue                        # the page's corner brackets
        if rect.width > width * 0.7 or rect.height > 60:
            continue
        boxes.append(rect)
    if not boxes:
        return None
    box = pymupdf.Rect(boxes[0])
    for rect in boxes[1:]:
        box |= rect
    if box.width < 40 or box.height < 12:
        return None
    # a little air round the artwork: the paths carry a stroke, and its ink
    # sits outside the geometry the rectangles report
    return pymupdf.Rect(box.x0 - 4, box.y0 - 4, box.x1 + 4, box.y1 + 4)


# The wording is the user's own, and it is deliberately general: a pack can
# combine questions from several papers, so anything paper-specific would be
# wrong on the cover of half of them.
COVER_INSTRUCTIONS = (
    "Write your Name and seat number in the spaces provided",
    "Answer all questions",
    "Write using dark blue or black pen",
    "You may use a pencil for drawings and diagrams.",
    "At the end of the exam fasten all your work securely together",
)


def add_page_numbers(doc, skip_first=True, styles=None):
    """
    The page number in the header of every page but the cover.

    A bare digit, centred, in the paper's own number slot: same size, colour
    and height as the source paper prints it.  It counts the cover, so the
    first question page is 2 and the number matches where the reader actually
    is.  Y is not printed - the number alone is what Cambridge prints.

    `styles` holds one entry per body page, in page order, as returned by
    page_number_style.  A page with no entry falls back to 11pt near-black in
    the same place.
    """
    fallback = (A4_WIDTH / 2.0, 48.5, 11.0, (0.137, 0.122, 0.125))
    for index, page in enumerate(doc):
        if skip_first and index == 0:
            continue
        style = None
        if styles:
            pos = index - 1 if skip_first else index
            if 0 <= pos < len(styles) and styles[pos]:
                style = styles[pos][0]
        centre, baseline, size, colour = style or fallback
        text = str(index + 1)
        width = pymupdf.get_text_length(text, fontname="helv", fontsize=size)
        page.insert_text((centre - width / 2.0, baseline), text,
                         fontname="helv", fontsize=size, color=colour)


def add_turn_over(doc, styles=None, only_first=False, odd_only=False,
                  skip_first=False, style=None):
    """
    "[Turn over" in the bottom right corner, where the paper prints it.

    Cambridge puts it on the front of every sheet, so `odd_only` prints it on
    the odd pages and never on the last page of the document.  Mark schemes are
    the exception: every source mark scheme checked prints it on its first page
    only, so `only_first` matches that.  The corner is read from the source,
    including its size and colour.
    """
    fallback = (538.6, 785.2, 10.0, (0.137, 0.122, 0.125), "[Turn over")
    last = len(doc) - 1
    for index, page in enumerate(doc):
        if index == last:
            continue
        if skip_first and index == 0:
            continue
        if only_first and index != 0:
            continue
        if odd_only and (index + 1) % 2 == 0:
            continue
        chosen = style
        if chosen is None and styles:
            pos = index - 1 if skip_first else index
            if 0 <= pos < len(styles) and styles[pos]:
                chosen = styles[pos][1]
        right, baseline, size, colour, text = chosen or fallback
        width = pymupdf.get_text_length(text, fontname="hebo", fontsize=size)
        page.insert_text((right - width, baseline), text, fontname="hebo",
                         fontsize=size, color=colour)


MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")


def cover_spans(page):
    """Every text span on the paper's cover, in reading order."""
    spans = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line["spans"]:
                if span["text"].strip():
                    spans.append(span)
    return spans


DURATION_TEXT = re.compile(r"^\s*\d+\s*(?:hour|hours|minute|minutes)\b", re.I)
TOTAL_MARK = re.compile(r"\[\s*total\s*:?\s*(\d{1,3})\s*\]", re.I)
BRACKET_MARK = re.compile(r"\[\s*(\d{1,3})\s*\]")


def cover_lines(page):
    """[(y, spans, text)] - the cover's text lines, top to bottom."""
    rows = {}
    for span in cover_spans(page):
        key = None
        for known in rows:
            if abs(known - span["bbox"][1]) <= 2.5:
                key = known
                break
        rows.setdefault(key if key is not None else span["bbox"][1], []).append(span)
    out = []
    for y in sorted(rows):
        spans = sorted(rows[y], key=lambda s: s["bbox"][0])
        text = "".join(s["text"] for s in spans).strip()
        out.append((y, spans, text))
    return out


def duration_span(page):
    """The "1 hour 45 minutes" line in the title block, if the paper has one."""
    for span in cover_spans(page):
        if not (120 <= span["bbox"][1] <= 320):
            continue
        if DURATION_TEXT.match(span["text"]):
            return span
    return None


def information_block(page):
    """(heading span, [(y, spans, text)]) for the paper's INFORMATION block."""
    heading = None
    for span in cover_spans(page):
        if span["text"].strip().upper().startswith("INFORMATION") and span["bbox"][1] > 380:
            heading = span
            break
    if heading is None:
        return None, []
    rows = []
    for y, spans, text in cover_lines(page):
        # The heading's own box reaches into the first bullet's line, so the
        # cut is made at its baseline.  The "This document has N pages" line
        # sits in the footer and is not part of this block.
        if y <= heading["origin"][1] or y > page.rect.height - 130:
            continue
        if "this document has" in text.lower():
            continue
        if text.strip("\u25cf\u2022 "):
            rows.append((y, spans, text))
    return heading, rows


def bullet_text(text):
    """A bullet line's words, without the bullet mark in front of it."""
    return text.strip().lstrip("\u25cf\u2022").strip()


def question_marks(block, part=False):
    """
    The marks a cropped question carries, and how they were read.

    A question that has parts closes with its own "[Total: 25]", which is the
    figure to use - adding every bracket in the crop as well would count the
    parts and then the total twice.  When there is no total line the brackets
    are the only marks there are, so they are added up: a part with sub-parts
    prints one bracket per sub-part and no total, and taking just the last one
    would report a single sub-part's mark for the whole part.
    """
    text = "\n".join(page.get_text() for page in block)
    totals = TOTAL_MARK.findall(text)
    # A part cut on its own can still carry the question's closing "[Total: 25]"
    # if that line sits at the end of the part; it belongs to the whole question,
    # not to this part, so a part selection never uses it.
    if totals and not part:
        return int(totals[-1]), "total"
    brackets = [int(value) for value in BRACKET_MARK.findall(text)]
    if brackets:
        if len(brackets) == 1:
            return brackets[0], "bracket"
        return sum(brackets), "sum of %d brackets" % len(brackets)
    return None, None


def one_mark_each(doc):
    """
    Does the paper itself say each correct answer scores one mark?

    Read from the paper's own cover rather than guessed from the absence of
    brackets: a multiple-choice paper prints no marks beside its questions, but
    it does say "Each correct answer will score one mark", and that is what
    makes the number of questions a total.
    """
    if doc is None:
        return False
    try:
        text = " ".join(doc[0].get_text().split()).lower()
    except Exception:
        return False
    return "each correct answer" in text and "one mark" in text


def is_date_span(span):
    """
    Is this span part of the sitting and year line?

    The papers print it as "May/June 2024", "October/November 2025" or, on a
    single-session paper, "May/June 2026", always in the title block beside the
    paper code - never in the footer, which is why the band is bounded.
    """
    text = span["text"].strip()
    if not text or span["bbox"][1] > 320 or span["bbox"][3] < 120:
        return False
    if re.fullmatch(r"(19|20)\d{2}", text):
        return True
    for word in re.split(r"[/\s]+", text):
        for month in MONTHS:
            if word and month.startswith(word[:3].title()) and len(word) >= 3:
                return True
    return False


def instruction_block(page):
    """
    (heading span, bottom y) of the paper's own INSTRUCTIONS block.

    The pack replaces those instructions with its own five lines, so the block
    has to be found rather than assumed: it sits in a different place on a
    multiple-choice paper than on a written one.
    """
    heading = None
    for span in cover_spans(page):
        text = span["text"].strip().upper()
        if heading is None:
            if text.startswith("INSTRUCTION") and span["bbox"][1] < 620:
                heading = span
            continue
        if text.startswith("INFORMATION"):
            return heading, span["bbox"][1]
    if heading is not None:
        return heading, heading["bbox"][1] + 140
    return None, None


def paint_out(page, box, pad=1.5):
    """Cover something over in white - nothing moves, the hole is filled."""
    page.draw_rect(pymupdf.Rect(box.x0 - pad, box.y0 - pad,
                                box.x1 + pad, box.y1 + pad),
                   color=None, fill=(1, 1, 1), overlay=True)


def cover_page(out, source=None, facts=None):
    """
    The front page of the questions PDF: the paper's own cover.

    Copied whole - the logo, the candidate boxes, the barcode, the title line,
    the rules and the footer - and only what would be wrong on a pack is
    painted out: the sitting and year, and the paper's own instructions, which
    the pack's five lines take the place of.  Nothing is reflowed: what goes is
    covered over, so everything around it stays exactly where the paper put it.
    """
    page = out.new_page(width=A4_WIDTH, height=A4_HEIGHT)
    if source is None:
        return plain_cover(page)

    src_doc, pno = source
    src = src_doc[pno]
    page.show_pdf_page(page.rect, src_doc, pno)

    # The cover is the paper's own, so it names the paper, the subject and the
    # printer.  A pack mixes papers: none of that is true of it.  The barcode,
    # the margin barcode and those lines go, and one line for the whole pack
    # takes their place at the foot of the cover.
    page.draw_rect(pymupdf.Rect(0, 0, page.rect.width * 0.46,
                                page.rect.height * 0.105),
                   color=None, fill=(1, 1, 1), overlay=True)
    page.draw_rect(pymupdf.Rect(0, page.rect.height * 0.15, 52,
                                page.rect.height * 0.70),
                   color=None, fill=(1, 1, 1), overlay=True)
    subject_names = {name.upper() for name in SUBJECTS.values()}
    for block in src.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line["spans"]).strip()
            low = text.lower()
            if not text:
                continue
            if not (text.upper() in subject_names or low.startswith("paper ")
                    or "pb/sw" in low or is_band_word(text.split()[0])
                    or re.fullmatch(r"(?:19|20)\d{2}", text)
                    or re.fullmatch(r"\d{4}/\d{1,2}", text)):
                continue
            box = pymupdf.Rect(line["bbox"])
            page.draw_rect(pymupdf.Rect(box.x0 - 2, box.y0 - 2,
                                        box.x1 + 2, box.y1 + 2),
                           color=None, fill=(1, 1, 1), overlay=True)
    page.insert_text((PAGE_MARGIN_X, A4_HEIGHT - 40.0), COPYRIGHT_LINE,
                     fontname="helv", fontsize=8, color=(0.35, 0.35, 0.35))

    # Some sites print their own name or address in the bottom margin, below
    # anything the paper itself prints.  The paper's own lowest line is the
    # copyright at about 788, so the band below that is cleared.
    page.draw_rect(pymupdf.Rect(0, A4_HEIGHT - 28, A4_WIDTH, A4_HEIGHT),
                   color=None, fill=(1, 1, 1), overlay=True)

    # The date: a pack mixes years, and often sittings, so any date the paper
    # prints on its cover would be a claim about the pack that is not true.
    for span in cover_spans(src):
        if is_date_span(span):
            paint_out(page, pymupdf.Rect(span["bbox"]), pad=1.2)

    heading, bottom = instruction_block(src)
    if heading is not None:
        for span in cover_spans(src):
            if heading["bbox"][1] - 1 <= span["bbox"][1] <= bottom - 1:
                paint_out(page, pymupdf.Rect(span["bbox"]), pad=1.2)
        y = heading["origin"][1]
        page.insert_text((heading["bbox"][0], y), "INSTRUCTIONS",
                         fontname="hebo", fontsize=heading["size"],
                         color=(0, 0, 0))
        y += 13.0
        for line in COVER_INSTRUCTIONS:
            page.draw_circle(pymupdf.Point(heading["bbox"][0] + 2.2, y - 3.4), 1.7,
                             color=None, fill=(0, 0, 0), overlay=True)
            page.insert_text((heading["bbox"][0] + 21.3, y), line,
                             fontname="helv", fontsize=10, color=(0, 0, 0))
            y += 13.0

    facts = facts or {}

    # The duration belongs to the paper.  A pack drawn from one paper number
    # keeps it; one that mixes paper numbers has no single duration, so the
    # line goes rather than telling the reader something untrue.
    if not facts.get("duration", True):
        span = duration_span(src)
        if span is not None:
            paint_out(page, pymupdf.Rect(span["bbox"]), pad=1.2)

    # No insert travels with a pack, so the line that promises one goes too.
    limit = heading["bbox"][1] if heading is not None else 340.0
    for y, spans, text in cover_lines(src):
        if 120.0 <= y <= limit and "insert" in text.lower():
            for span in spans:
                paint_out(page, pymupdf.Rect(span["bbox"]), pad=1.2)

    # The paper's INFORMATION block states its own question count and total
    # mark.  Both are rewritten for this pack, in the paper's own words, and
    # anything else the paper said there is kept.
    info, rows = information_block(src)
    if info is not None:
        for span in [info] + [sp for y, spans, text in rows for sp in spans]:
            paint_out(page, pymupdf.Rect(span["bbox"]), pad=1.2)
        lines = []
        count = facts.get("questions")
        if count:
            lines.append("There %s %d question%s on this paper."
                         % ("is" if count == 1 else "are", count,
                            "" if count == 1 else "s"))
        if facts.get("marks"):
            lines.append("The total mark for this paper is %d."
                         % facts["marks"])
        for y, spans, text in rows:
            words = bullet_text(text)
            low = words.lower()
            if not words:
                continue
            if "total mark" in low or "insert" in low or "questions on this paper" in low:
                continue
            lines.append(words)
        y = info["origin"][1]
        page.insert_text((info["bbox"][0], y), "INFORMATION",
                         fontname="hebo", fontsize=info["size"], color=(0, 0, 0))
        y += 13.0
        for line in lines:
            page.draw_circle(pymupdf.Point(info["bbox"][0] + 2.2, y - 3.4), 1.7,
                             color=None, fill=(0, 0, 0), overlay=True)
            page.insert_text((info["bbox"][0] + 21.3, y), line,
                             fontname="helv", fontsize=10, color=(0, 0, 0))
            y += 13.0
    return page


def plain_cover(page):
    """The cover used when no source page could be read: heading and lines only."""
    left = PAGE_MARGIN_X
    page.insert_text((left, A4_HEIGHT - 40.0), COPYRIGHT_LINE,
                     fontname="helv", fontsize=8, color=(0.35, 0.35, 0.35))
    page.insert_text((left, 150.0), "Cambridge IGCSE", fontname="hebo",
                     fontsize=19, color=(0, 0, 0))
    page.insert_text((left, 172.0), "Selected questions", fontname="helv",
                     fontsize=12.5, color=(0.25, 0.25, 0.25))
    page.draw_line(pymupdf.Point(left, 184.0), pymupdf.Point(A4_WIDTH - left, 184.0),
                   color=(0.45, 0.45, 0.45), width=1.0)
    y = 240.0
    page.insert_text((left, y), "INSTRUCTIONS", fontname="hebo", fontsize=10,
                     color=(0, 0, 0))
    y += 14.0
    for line in COVER_INSTRUCTIONS:
        page.draw_circle(pymupdf.Point(left + 2.2, y - 3.4), 1.7, color=None,
                         fill=(0, 0, 0), overlay=True)
        page.insert_text((left + 21.3, y), line, fontname="helv", fontsize=10,
                         color=(0, 0, 0))
        y += 13.0
    return page


def fix_cover_count(doc):
    """
    Make the cover's "This document has N pages" count this document.

    The paper's own count is the count of the paper; a pack of selected
    questions is a different length, so the sentence is rewritten in place,
    with the number still bold and the line still centred.
    """
    page = doc[0]
    floor = page.rect.height - 130
    spans = [s for s in cover_spans(page) if s["bbox"][1] > floor]
    lead = next((s for s in spans if "This document has" in s["text"]), None)
    if lead is None:
        return
    line = [s for s in spans
            if lead["bbox"][1] - 2 <= s["bbox"][1] <= lead["bbox"][3] + 2]
    box = pymupdf.Rect(min(s["bbox"][0] for s in line), min(s["bbox"][1] for s in line),
                       max(s["bbox"][2] for s in line), max(s["bbox"][3] for s in line))
    paint_out(page, box, pad=1.5)

    size = lead["size"]
    colour = (0, 0, 0)
    before = "This document has "
    number = str(len(doc))
    after = " pages. Any blank pages are indicated."
    w1 = pymupdf.get_text_length(before, fontname="helv", fontsize=size)
    w2 = pymupdf.get_text_length(number, fontname="hebo", fontsize=size)
    w3 = pymupdf.get_text_length(after, fontname="helv", fontsize=size)
    x = (page.rect.width - (w1 + w2 + w3)) / 2.0
    baseline = lead["origin"][1]
    page.insert_text((x, baseline), before, fontname="helv", fontsize=size, color=colour)
    page.insert_text((x + w1, baseline), number, fontname="hebo", fontsize=size, color=colour)
    page.insert_text((x + w1 + w2, baseline), after, fontname="helv", fontsize=size, color=colour)


def index_page(out, heading, subtitle, rows, sources_title, sources):
    width, height = A4_WIDTH, A4_HEIGHT
    page = out.new_page(width=width, height=height)
    y = 64
    page.insert_text((56, y), heading, fontname="hebo", fontsize=16); y += 24
    for line in subtitle:
        page.insert_text((56, y), line, fontname="helv", fontsize=9,
                         color=(0.3, 0.3, 0.3)); y += 13
    y += 14
    page.insert_text((56, y), "Paper", fontname="hebo", fontsize=9)
    page.insert_text((190, y), "Questions", fontname="hebo", fontsize=9)
    page.insert_text((300, y), "Page", fontname="hebo", fontsize=9)
    y += 6
    page.draw_line(pymupdf.Point(56, y), pymupdf.Point(539, y),
                   color=(0.6, 0.6, 0.6), width=0.6)
    y += 14
    for code, label, pg, title in rows:
        page.insert_text((56, y), code, fontname="helv", fontsize=9)
        page.insert_text((190, y), label, fontname="helv", fontsize=9)
        page.insert_text((300, y), str(pg), fontname="helv", fontsize=9)
        page.insert_text((330, y), title, fontname="helv", fontsize=7.5,
                         color=(0.35, 0.35, 0.35))
        y += 14
    if sources:
        y += 16
        page.insert_text((56, y), sources_title, fontname="hebo", fontsize=9); y += 14
        for line in sources:
            page.insert_text((56, y), line, fontname="helv", fontsize=7,
                             color=(0.25, 0.25, 0.25)); y += 10
    return page


def paper_title(qp_doc):
    """The real title from the cover, e.g. 'Paper 1 Multiple Choice (Core)'."""
    for line in qp_doc[0].get_text().splitlines():
        line = line.strip()
        if re.match(r"^Paper\s+\d", line) and len(line) < 70:
            return re.sub(r"\s{2,}", " ", line)
    return None


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def specs_from_arguments(args):
    """Every value on the command line: no menus, exactly as before."""
    subject = args.subject.strip()
    if subject not in SUBJECTS:
        sys.exit("Unknown subject '%s'. Known: %s\nAdd a new one to SUBJECTS at the top of the script."
                 % (subject, ", ".join(sorted(SUBJECTS))))
    session = normalise_session(args.session)
    year = normalise_year(args.year)
    papers = [p.strip() for p in args.paper]
    if len(args.questions) == 1 and len(papers) > 1:
        questions = [parse_selection(args.questions[0])] * len(papers)
    elif len(args.questions) == len(papers):
        questions = [parse_selection(q) for q in args.questions]
    else:
        sys.exit("Give one --questions per --paper (or a single one to use for every paper).")
    return [dict(subject=subject, paper=p, session=session, year=year, questions=q)
            for p, q in zip(papers, questions)]


def prefill_from_arguments(args):
    """Whatever was given on the command line seeds the menus."""
    prefill = {}
    if args.subject and args.subject.strip() in SUBJECTS:
        prefill["subject"] = args.subject.strip()
    if args.year:
        try:
            prefill["year"] = normalise_year(args.year)
        except ValueError:
            pass
    if args.session:
        try:
            prefill["session"] = normalise_session(args.session)
        except ValueError:
            pass
    if args.paper and len(args.paper) == 1:
        prefill["paper"] = args.paper[0].strip()
    if args.questions and len(args.questions) == 1:
        try:
            prefill["questions"] = parse_selection(args.questions[0])
        except ValueError:
            pass
    return prefill


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Cut chosen questions (and their mark-scheme entries) out of a Cambridge IGCSE paper.")
    parser.add_argument("--subject", help="subject code, e.g. 0625")
    parser.add_argument("--paper", action="append",
                        help="paper code, e.g. 11 / 31 / 41. Repeat for several papers.")
    parser.add_argument("--session", help="M/J, O/N or F/M")
    parser.add_argument("--year", help="four-digit year, e.g. 2020")
    parser.add_argument("--questions", action="append",
                        help="question numbers, e.g. 1-5 or 1,2. Repeat once per --paper.")
    parser.add_argument("--outdir", help="where to write the PDFs (default: next to this script)")
    parser.add_argument("--cache-dir",
                        help="folder that keeps every downloaded paper (default: %s)"
                             % CACHE_FOLDER)
    parser.add_argument("--cache-info", action="store_true",
                        help="show the paper folder and how much space it takes, then stop")
    parser.add_argument("--clear-cache", action="store_true",
                        help="delete every downloaded paper, then stop")
    parser.add_argument("--debug", action="store_true", help="print what was detected")
    parser.add_argument("--version", action="version", version=version_text(),
                        help="show which version of this script is running")
    args = parser.parse_args(argv)

    outdir = Path(args.outdir) if args.outdir else Path(__file__).resolve().parent
    outdir.mkdir(parents=True, exist_ok=True)

    cache = Path(args.cache_dir).expanduser() if args.cache_dir else default_cache_dir()
    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        sys.exit("Cannot use the paper folder %s (%s)." % (cache, exc))

    if args.cache_info or args.clear_cache:
        count, size = cache_usage(cache)
        print("Paper folder: %s" % cache)
        print("%d file%s, %s" % (count, plural(count), human_size(size)))
        if args.clear_cache:
            if count:
                removed, freed = clear_cache(cache)
                print("Deleted %d file%s, freed %s."
                      % (removed, plural(removed), human_size(freed)))
            else:
                print("Nothing to delete.")
        return 0

    analyses = {}
    given = args.subject and args.paper and args.session and args.year and args.questions
    if given:
        specs = specs_from_arguments(args)
    else:
        if any([args.subject, args.paper, args.session, args.year, args.questions]):
            print("Some arguments are missing, so I will ask for the rest.")
        try:
            specs, analyses = wizard(outdir, prefill_from_arguments(args),
                                     args.debug, cache=cache)
        except Quit:
            print(paint("\nStopped. Nothing was written.", "warn"))
            return 0
        if not specs:
            return 1

    for spec in specs:
        if spec["subject"] not in SUBJECTS:
            sys.exit("Unknown subject '%s'. Known: %s"
                     % (spec["subject"], ", ".join(sorted(SUBJECTS))))

    build(specs, outdir, args.debug, analyses, cache=cache)
    kept, kept_size = cache_usage(cache)
    if kept:
        print("\n%d paper%s kept in %s (%s), so the next run will not download "
              "them again." % (kept, plural(kept), cache, human_size(kept_size)))
    return 0


def build(specs, outdir, debug=False, analyses=None, availability=None,
          cache=None):
    """Download, cut and write both PDFs. Returns (questions_pdf, mark_scheme_pdf)."""
    analyses = analyses or {}
    cache_dir = Path(cache) if cache else default_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    availability = availability or Availability(cache_dir)
    cache = cache_dir
    # ------------------------------------------------------------------
    # Fetch and analyse every paper first, so nothing is written until all
    # of it is known to be good.
    # ------------------------------------------------------------------
    final_spec = specs[-1] if specs else None
    final_item = (final_spec["questions"][-1]
                  if final_spec and final_spec["questions"] else None)
    for spec in specs:
        subject, paper, session, year = spec["subject"], spec["paper"], spec["session"], spec["year"]
        label = SESSIONS[session][2]
        code = "%s/%s/%s/%d" % (subject, paper, session, year)
        tag = "%s_%s_%s%02d" % (subject, paper, SESSIONS[session][0], year % 100)
        spec.update(code=code, tag=tag, label=label)

        prepared = analyses.get(tag)
        if prepared:
            # the menus already fetched and read this paper
            spec["qp_path"] = prepared["path"]
            spec["qp_source"] = prepared["qp_source"]
            spec["qp_url"] = prepared["qp_url"]
            if prepared.get("qp_note"):
                spec.setdefault("notes", []).append(prepared["qp_note"])
        else:
            qp_name = file_name(subject, paper, session, year, "qp")
            ms_name = file_name(subject, paper, session, year, "ms")
            if (availability.cached_ok(qp_name, cache / qp_name)
                    and availability.cached_ok(ms_name, cache / ms_name)):
                print("Using the copy of %s already in the paper folder ..." % code)
            else:
                print("Downloading %s ..." % code)
            try:
                got = fetch_file("qp", subject, paper, session, year, cache,
                                 availability)
            except PaperUnavailable as exc:
                sys.exit(exc.report() + "\nNothing was written.")
            spec["qp_path"] = got["path"]
            spec["qp_source"] = got["source"]
            spec["qp_url"] = got["url"]
            if got["note"]:
                spec.setdefault("notes", []).append(got["note"])
        try:
            got = fetch_file("ms", subject, paper, session, year, cache,
                             availability)
            spec["ms_path"] = got["path"]
            spec["ms_source"] = got["source"]
            spec["ms_url"] = got["url"]
        except PaperUnavailable as exc:
            spec["ms_problem"] = "no mark scheme on any site"
            print(paint("   ! No mark scheme for %s." % code, "error"))
            for line in exc.report().split("\n"):
                print(paint("   !   " + line, "error"))
            print(paint("   !   The questions PDF is written without one; "
                        "the pack will not be complete.", "warn"))
            spec["ms_path"] = None

        if prepared:
            qp_doc = prepared["doc"]
            starts = prepared["starts"]
        else:
            qp_doc = normalise_rotation(pymupdf.open(spec["qp_path"]))
            starts = find_question_starts(qp_doc)
        if not starts:
            sys.exit("Could not find any question numbers in %s.\n"
                     "The paper may be a scan with no readable text, or an unusual layout.\n"
                     "File: %s" % (code, spec["qp_path"]))
        available = [s["q"] for s in starts]
        missing = [q for q, part in spec["questions"] if q not in available]
        if missing:
            sys.exit(
                "Question %s does not exist in %s.\n"
                "That paper has questions 1 to %d.\n"
                "Nothing was written." %
                (", ".join(str(q) for q in missing), code, available[-1])
            )
        detected = find_parts(qp_doc, starts)
        detected_subs = find_subparts(qp_doc, starts, detected)
        for q, part in spec["questions"]:
            if not part:
                continue
            letter, roman = split_part(part)
            letters = [item[0] for item in detected.get(q, [])]
            if letter not in letters:
                if letters:
                    sys.exit(
                        "Question %d in %s has no part (%s). It has %s.\n"
                        "Nothing was written."
                        % (q, code, letter,
                           ", ".join("(%s)" % l for l in letters)))
                sys.exit(
                    "Question %d in %s cannot be split - its parts could not be read "
                    "reliably.\nUse whole question numbers for this paper. Nothing was written."
                    % (q, code))
            if roman:
                found = (detected_subs.get(q) or {}).get(letter) or []
                romans = [item[0] for item in found]
                if roman not in romans:
                    if romans:
                        sys.exit(
                            "Question %d part (%s) in %s has sub-parts %s, not (%s).\n"
                            "Nothing was written."
                            % (q, letter, code,
                               ", ".join("(%s)" % r for r in romans), roman))
                    sys.exit(
                        "Question %d part (%s) in %s is not split into sub-parts.\n"
                        "Use %da for the whole part. Nothing was written."
                        % (q, letter, code, q))
        spec["starts"] = starts
        spec["available"] = available
        spec["title"] = paper_title(qp_doc)
        spec["subtitle"] = "Cambridge IGCSE %s (%s)%s - %s %d" % (
            SUBJECTS[subject], subject,
            " - " + spec["title"] if spec["title"] else "",
            label, year)
        spec["short"] = (spec["title"] or "")[:60]

        q_bounds = horizontal_bounds(qp_doc)
        parts = find_parts(qp_doc, starts)
        subs = find_subparts(qp_doc, starts, parts)
        blocks = {}
        chosen = list(spec["questions"])
        dropped = []
        kept = []
        for item in chosen:
            q, part = item
            segments = trim_end_matter(
                qp_doc, segments_for_item(qp_doc, starts, parts, q, part, subs))
            if not segments:
                sys.exit("%s in %s came out empty - stopping rather than writing a blank page."
                         % (selection_label(q, part), code))
            if has_removed_figure(qp_doc, segments):
                # Cambridge removed a picture from this part, so it cannot be
                # answered: leave that part out and keep the rest
                dropped.append(item)
                continue
            kept.append(item)
            blocks[item] = crop_question(qp_doc, segments, q_bounds)
            spec.setdefault("q_ends", {})[item] = segments[-1][0]
            first = segments[0]
            spec.setdefault("q_tops", {})[item] = (
                first[1] if first[1] <= content_top(qp_doc[first[0]]) + 2 else None)
            if debug:
                print("   %-8s pages %s" % (selection_label(q, part),
                                            [(p + 1, round(a), round(b)) for p, a, b in segments]))
        if dropped:
            spec["dropped"] = dropped
            spec["questions"] = kept
            for item in dropped:
                print(paint("   ! %s of %s has an image Cambridge removed, so it is "
                            "left out." % (selection_label(*item), code), "warn"))
            if not kept:
                sys.exit("Every question you chose in %s has an image that Cambridge "
                         "removed for copyright reasons.\nThere is nothing left to "
                         "print.\nNothing was written." % code)
        spec["q_blocks"] = blocks
        spec["qp_doc"] = qp_doc

        # ---------------- mark scheme ----------------
        if not spec.get("ms_path"):
            spec["ms_blocks"] = None
            continue
        ms_doc = normalise_rotation(pymupdf.open(spec["ms_path"]))
        ms_left = left_margin(ms_doc)
        rows = ms_rows(ms_doc, ms_left)
        spec["ms_rows"] = rows
        if debug:
            print("   mark-scheme rows: %s" % [(r["page"] + 1, r["q"], round(r["y"])) for r in rows][:40])
        if not rows:
            spec["ms_problem"] = "the mark scheme has no readable question table"
            print(paint("   ! The mark scheme for %s has no readable question "
                        "table." % code, "error"))
            spec["ms_blocks"] = None
            continue
        ms_available = sorted({r["q"] for r in rows})
        ms_missing = [selection_label(q, part) for q, part in spec["questions"]
                      if q not in ms_available]
        if ms_missing:
            spec["ms_problem"] = ("the mark scheme has no entry for %s"
                                  % ", ".join(ms_missing))
            print(paint("   ! The mark scheme for %s has no entry for %s."
                        % (code, ", ".join(ms_missing)), "error"))
            spec["ms_blocks"] = None
            continue
        # one row per question and a long table means a multiple-choice scheme:
        # cut one block for each run of neighbouring questions instead of one per question
        counts = {}
        for r in rows:
            counts[r["q"]] = counts.get(r["q"], 0) + 1
        multiple_choice = max(counts.values()) == 1 and len(ms_available) >= 20
        whole = [q for q, part in spec["questions"] if part is None]
        groups = []
        if multiple_choice and len(whole) == len(spec["questions"]):
            run = [whole[0]]
            for q in whole[1:]:
                if q == run[-1] + 1:
                    run.append(q)
                else:
                    groups.append((("Q%d" % run[0], "Q%d" % run[-1]), (run[0], None), (run[-1], None)))
                    run = [q]
            groups.append((("Q%d" % run[0], "Q%d" % run[-1]), (run[0], None), (run[-1], None)))
        else:
            for item in spec["questions"]:
                label = selection_label(*item)
                groups.append(((label,), item, item))
        m_bounds = horizontal_bounds(ms_doc)
        ms_blocks = []
        for (labels, first, last) in groups:
            if first[1] is None:
                span = ms_row_range(rows, first[0], None)
                segments = ms_block_segments(ms_doc, rows, first[0], last[0])
            else:
                span = ms_row_range(rows, first[0], first[1])
                segments = ms_segments_for_rows(ms_doc, rows, span[0], span[1]) if span else None
            if not segments:
                spec["ms_problem"] = ("the mark scheme could not be cut for %s"
                                      % labels[0])
                print(paint("   ! Could not cut the mark scheme for %s in %s."
                            % (labels[0], code), "error"))
                ms_blocks = None
                break
            ms_blocks.append((labels[0] if len(labels) == 1 else "%s-%s" % labels,
                              first, last,
                              crop_question(ms_doc, segments, m_bounds)))
            if debug:
                print("   MS %s pages %s" % (labels[0] if len(labels) == 1 else labels,
                                             [(p + 1, round(x), round(y)) for p, x, y in segments]))
        spec["ms_blocks"] = ms_blocks
        spec["ms_doc"] = ms_doc

    # ------------------------------------------------------------------
    # The pack's own numbering.  Every question is counted again in the order
    # this paper prints it, each part lettered from (a) and each sub-part
    # numbered from (i) - on the question, on the mark-scheme band, on the
    # mark-scheme row and in the index, so the two halves always agree.
    # ------------------------------------------------------------------
    pack_numbers = pack_labels(specs)
    for spec in specs:
        for item in spec.get("questions") or []:
            block = (spec.get("q_blocks") or {}).get(item)
            label = pack_numbers.get((id(spec), item[0], item[1]))
            if block is not None:
                mode = ("whole" if item[1] is None
                        else "section" if "(" not in item[1] else "branch")
                draw_item_label(block, label, mode)
        blocks = spec.get("ms_blocks")
        if not blocks:
            continue
        fixed = []
        for (label, first, last, block) in blocks:
            new = pack_numbers.get((id(spec), first[0], first[1]))
            if new is None:
                fixed.append((label, first, last, block))
                continue
            if first != last:
                tail = pack_numbers.get((id(spec), last[0], last[1]))
                if tail and tail != new:
                    new = "%s-%s" % (new, tail)
            old = ms_prefix(*first) if first[1] is not None else str(first[0])
            redraw_ms_label(block, old, new)
            fixed.append(("Q" + new, first, last, block))
        spec["ms_blocks"] = fixed

    final_spec = None
    final_item = None
    for spec in reversed(specs):
        ends = spec.get("q_ends") or {}
        for item in reversed(spec["questions"]):
            if item in ends:
                final_spec, final_item = spec, item
                break
        if final_spec is not None:
            break

    # ------------------------------------------------------------------
    # Questions PDF
    # ------------------------------------------------------------------
    body = pymupdf.open()
    pages = A4Pages(body)
    index_rows = []
    for spec in specs:
        pages.style = (paper_number_style(spec.get("qp_doc")),
                       paper_turn_over_style(spec.get("qp_doc")))
        # a multiple-choice paper is a stack of short questions: a tighter gap
        # between them, and no reproduced top margin, packs far more to a page
        short_questions = one_mark_each(spec.get("qp_doc"))
        pages.gap = MCQ_GAP if short_questions else BETWEEN_QUESTIONS
        for q, part in spec["questions"]:
            block = spec["q_blocks"][(q, part)]
            top_gap = None if short_questions else (spec.get("q_tops") or {}).get((q, part))
            first_page = pages.add_question(block, top_gap)
            index_rows.append((spec["code"], selection_label(q, part),
                               first_page + 1, spec["short"]))

    if len(specs) == 1:
        stem = specs[0]["tag"]
    else:
        stem = specs[0]["subject"]
    questions_pdf = outdir / ("%s-questions.pdf" % stem)

    subject_names = sorted({SUBJECTS[s["subject"]] for s in specs})

    # The closing page always carries the copyright line of the paper the last
    # question came from - it is what shows the material is Cambridge's - and
    # never the paper code beside it.
    if final_spec and final_item and pages.page is not None:
        pno = (final_spec.get("q_ends") or {}).get(final_item)
        if pno is not None:
            source_page = final_spec["qp_doc"][pno]
            box = footer_box(source_page)
            if box:
                if pages.y > A4_HEIGHT - 70:      # no room: start a page
                    pages.new_page()
                # the pack says it once, on the cover; the last question's page
                # carries no second copyright line
                line = footer_line(source_page)
                on_line = [w for w in source_page.get_text("words")
                           if line and line[0] <= w[1] <= line[1]]
                kept = " ".join(w[4] for w in footer_words(source_page))
                codes = " ".join(w[4] for w in on_line
                                 if looks_like_code(w[4]))
                final_spec["footer_note"] = (pno + 1, kept, codes)

    # The questions PDF opens with a cover that carries no paper, session or
    # year, then goes straight into the questions.
    # The cover is the first paper's own first page, copied whole.
    cover_source = None
    for spec in specs:
        if spec.get("qp_doc") is not None:
            cover_source = (spec["qp_doc"], 0)
            break

    # What the cover has to say about this pack: how many questions were
    # chosen, what their marks add up to, and whether one paper's duration
    # still applies.
    questions_total = 0
    marks = 0
    marks_known = True
    mark_notes = []
    for spec in specs:
        picked = []
        unknown = []
        for item in spec["questions"]:
            if item[0] not in picked:
                picked.append(item[0])
            value, how = question_marks(spec["q_blocks"][item], part=item[1] is not None)
            if value is None:
                unknown.append(item)
            else:
                marks += value
                mark_notes.append("%s %d (%s)" % (selection_label(*item), value, how))
        if unknown:
            if one_mark_each(spec.get("qp_doc")):
                # the paper says each correct answer scores one mark, so the
                # questions chosen are the marks
                marks += len(unknown)
                for item in unknown:
                    mark_notes.append("%s 1 (one mark per question)"
                                      % selection_label(*item))
            else:
                marks_known = False
                for item in unknown:
                    mark_notes.append("%s ?" % selection_label(*item))
        questions_total += len(picked)
    paper_kinds = {(spec["code"].split("/")[1] if "/" in spec["code"]
                    else spec["code"])[:1] for spec in specs}
    cover_facts = {"questions": questions_total,
                   "marks": marks if (marks_known and marks) else None,
                   "duration": len(paper_kinds) == 1}

    out = pymupdf.open()
    cover_page(out, cover_source, cover_facts)
    out.insert_pdf(body)
    add_page_numbers(out, styles=pages.styles)
    add_turn_over(out, styles=pages.styles, odd_only=True, skip_first=True)
    fix_cover_count(out)
    out.save(str(questions_pdf), garbage=4, deflate=True)
    questions_pages = len(out)

    # ------------------------------------------------------------------
    # Mark scheme PDF
    # ------------------------------------------------------------------
    ms_specs = [s for s in specs if s.get("ms_blocks")]
    ms_pdf = None
    if ms_specs:
        body = pymupdf.open()
        pages = A4Pages(body)
        # Mark schemes print no code of their own, so their numbers take the
        # slot and style of the paper they belong to.
        pages.style = (
            next((paper_number_style(s.get("qp_doc")) for s in ms_specs
                  if s.get("qp_doc") is not None), None),
            paper_turn_over_style(ms_specs[0].get("ms_doc")),
        )
        index_rows = []
        for spec in ms_specs:
            for (label, first, last, block) in spec["ms_blocks"]:
                title = "%s  -  Mark scheme: %s" % (spec["code"], label)
                band = 26.0 + 6.0
                pages.ensure(band + pages.drawn(block, 0)[1] + 4)
                pages.add_band(title, spec["subtitle"], 26.0)
                started = None
                for index in range(len(block)):
                    placed = pages.add(block, index)
                    if started is None:
                        started = placed
                index_rows.append((spec["code"], label, started + 1, spec["short"]))
        ms_pdf = outdir / ("%s-mark-scheme.pdf" % stem)
        out = pymupdf.open()
        index_page(
            out, "Cambridge IGCSE %s - mark schemes" % " / ".join(subject_names),
            ["Mark scheme entries for exactly the questions in the questions PDF, in the same order.",
             "Each block is labelled with its paper code and question number."],
            index_rows,
            "Mark scheme sources",
            ["%s  [%s]:  %s" % (s["code"], s.get("ms_source") or "cache", s["ms_url"])
             for s in ms_specs],
        )
        out.insert_pdf(body)
        add_page_numbers(out, styles=pages.styles)
        add_turn_over(out, only_first=True, style=pages.style[1])
        out.save(str(ms_pdf), garbage=4, deflate=True)
        ms_pages = len(out)
    else:
        ms_pages = 0

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    print()
    print(paint("Done.", "ok"))
    print(paint("  Questions PDF : %s  (%d pages)" % (questions_pdf, questions_pages),
                "ok"))
    if ms_pdf:
        print(paint("  Mark scheme   : %s  (%d pages)" % (ms_pdf, ms_pages), "ok"))
    missing_ms = [(spec["code"], spec.get("ms_problem"))
                  for spec in specs if not spec.get("ms_blocks")]
    if not ms_pdf and not missing_ms:
        print(paint("  Mark scheme   : not produced (see the warning above)", "warn"))
    for code, why in missing_ms:
        print(paint("  Mark scheme   : MISSING for %s - %s"
                    % (code, why or "no mark scheme"), "error"))
    if missing_ms:
        print(paint("  %d of %d paper%s in this pack came out without a mark "
                    "scheme. Check before handing it over."
                    % (len(missing_ms), len(specs),
                       "" if len(specs) == 1 else "s"), "warn"))
    print(paint("  Cover states  : %d question%s, %s  [%s]"
                % (cover_facts["questions"],
                   "" if cover_facts["questions"] == 1 else "s",
                   ("%d mark%s" % (cover_facts["marks"],
                                   "" if cover_facts["marks"] == 1 else "s"))
                   if cover_facts["marks"] else "no total mark",
                   ", ".join(mark_notes)), "dim"))
    if not cover_facts["duration"]:
        print("                  (mixed paper numbers, so the duration is removed)")
    print("  Paper folder  : %s" % cache)
    print()
    print("  Papers in this pack:")
    for spec in specs:
        print("    %-22s %-46s questions %-12s [%s]"
              % (spec["code"], console_safe(spec["short"]),
                 format_selection(spec["questions"]), spec.get("qp_source") or "cache"))
        for note in spec.get("notes") or []:
            print(paint("      note: %s" % note, "warn"))
        if spec.get("dropped"):
            print(paint("      left out      : %s - Cambridge removed an image from %s"
                        % (format_selection(spec["dropped"]),
                           "it, so that part is not in the pack"
                           if len(spec["dropped"]) == 1
                           else "them, so those parts are not in the pack"),
                        "warn"))
        footer = spec.get("footer_note")
        if footer:
            page_no, kept, codes = footer
            print("      closing page  : %s"
                  % console_safe(kept.replace("©", "(c)")))
            print("      left out      : %s"
                  % (console_safe(codes) or "no paper code found"))
    return questions_pdf, ms_pdf


if __name__ == "__main__":
    asked_questions = len(sys.argv) == 1
    try:
        status = main()
    except KeyboardInterrupt:
        print(paint("\nCancelled.", "warn"))
        status = 1
    except (ValueError, OSError) as exc:
        # a typo in an argument should read like a sentence, not a traceback
        print("\n" + str(exc))
        status = 1
    if asked_questions:
        # started by double-click: keep the window open so the paths stay
        # on screen instead of vanishing with the console
        try:
            input("\nPress Enter to close this window...")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(status)
