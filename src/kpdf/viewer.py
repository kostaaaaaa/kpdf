"""
kpdf - a small keyboard-driven PDF viewer with keyboard-triggered link previews.

Usage:         kpdf paper.pdf          (also: python -m kpdf paper.pdf)
               kpdf --synctex-forward LINE:COLUMN:FILE.tex paper.pdf
                                       (SyncTeX forward search, for vimtex; see the README)
               kpdf --version

Keys
  h j k l        scroll left / down / up / right
  w / s          fit width / fit height
  t / b          top / bottom of the current page
  T / B          top of first page / bottom of last page
  <number>       jump to that page (digits are buffered; Enter jumps now)
  J / K          next / previous page
  Ctrl-d / u     half-screen down / up      Space / PageDown / PageUp: screen
  + / -          zoom in / out
  c              table of contents (left panel): j / k or Up / Down move, Enter jumps, Esc closes
                 type an entry's number (shown beside it) to select it; Enter then jumps
  f              search the text: type, Enter to run it; n / N = next / previous match
  /  and  ?      cycle forward / backward through internal links
                 (citations, figures, tables, equations, sections) and
                 show a preview of the destination.  (? is Shift+/ on US keyboards)
  Tab / Shift-Tab  same as / and ?
  Esc            close preview / search (or cancel a half-typed page number)
  Enter          follow the selected link
  Backspace / Ctrl-o   go back to where you were before following a link / jumping
  i              invert colours
  p              presentation mode: fullscreen, one slide at a time, size locked
  v              word cursor: h / l (or b / w) previous / next word, j / k line below / above,
                 0 / $ start / end of the line, ( / ) previous / next sentence; Esc hides it.
                 In it, v / V select words / whole lines (V on its own starts a line selection),
                 is selects the sentence, o goes to the other end, y yanks to the clipboard
  E              SyncTeX: open the source line of the word under the cursor (else the first
                 word on screen) in the editor ($KPDF_SYNCTEX_EDITOR, vimtex by default)
  Ctrl-\\      toggle the bottom PDF hotbar; h/j/k/l select, Enter opens
  q              quit
"""

import bisect
import contextlib
import math
import os
import re
import statistics
import sys
from collections import OrderedDict
from dataclasses import dataclass, field

# PyMuPDF 2.x imports its (unused here) ONNX layout module on `import pymupdf`, which costs ~0.5 s.
sys.modules.setdefault("pymupdf.layout", None)
try:
    import pymupdf as fitz
except ImportError:  # older PyMuPDF versions
    import fitz

from PyQt6.QtCore import (  # noqa: E402
    QFileSystemWatcher,
    QPointF,
    QProcess,
    QRectF,
    QSocketNotifier,
    Qt,
    QTimer,
)
from PyQt6.QtGui import (  # noqa: E402
    QClipboard,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from . import state, synctex  # noqa: E402
from .cursor import PageText  # noqa: E402
from .helpview import draw_help  # noqa: E402
from .helpview import layout as help_layout  # noqa: E402
from .search import PageSearch  # noqa: E402
from .searchbar import SearchBar  # noqa: E402
from .tree_sitter import PdfTreeSitter  # noqa: E402

# ----------------------------------------------------------------- tunables
GAP = 12  # px between pages
STEP = 70  # px per h/j/k/l press
ZOOM_STEP = 1.1
NUM_TIMEOUT_MS = 450  # wait this long for another digit of a page number
PREVIEW_MIN_SCALE = 1.3  # previews are rendered at least this readable
CACHE_BYTES = 512 * 1024 * 1024
BG = QColor(38, 38, 38)
ACCENT = QColor(140, 100, 167)
HIT = QColor(255, 220, 0, 95)  # search match
HIT_CUR = QColor(255, 140, 0, 150)  # the match n / N is on
CURSOR_FILL = QColor(140, 100, 167, 60)  # the word under the cursor (v)
SELECTION = QColor(140, 100, 167, 85)  # visual selection (v / V in the cursor)
FLASH_MS = 1800  # how long a status message ("yanked 12 words") stays
SYNC = QColor(140, 100, 167, 70)  # what a SyncTeX forward search (vimtex's \lv) points at
SYNC_MS = 2500  # how long it stays highlighted

# table of contents panel (c)
TOC_FRAC, TOC_MIN_W, TOC_MAX_W = 0.3, 240, 520  # width: share of the window, clamped (px)
TOC_BG = QColor(22, 22, 22, 245)
TOC_SEL = QColor(140, 100, 167, 120)
TOC_FG = QColor(220, 220, 240)
TOC_DIM = QColor(130, 130, 150)
# some PyMuPDF versions leave 'to' out of named outline entries but keep it in the name
TOC_NAME_RE = re.compile(r"zoom=[^,&]*,\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)")

# live reload (a recompile rewrites the PDF; the viewer picks the new copy up by itself)
RELOAD_DEBOUNCE_MS = 150  # wait for the burst of file events a compile produces to settle
RELOAD_RETRY_MS = 250  # re-check interval while the file is still being written
RELOAD_MAX_TRIES = 60  # ~15 s of waiting, then give up until the next file event

EQ_ABOVE, EQ_BELOW = 16, 54  # pt shown above/below an equation anchor
GENERIC_ABOVE, GENERIC_BELOW = 10, 130
FLOAT_MAX_H = 600  # pt, cap on figure/table previews

LABEL_RE = re.compile(r"^\s*(\[\d+[\d,\s\-–]*\]|\(\d+\)|\d{1,3}\.\s)")
CAP_RE = re.compile(r"^\s*(fig(ure)?|table|tab|algorithm|alg|scheme)\b\.?\s*[\dIVXLCS]", re.I)
EQNUM_RE = re.compile(r"\(\s*[A-Z]?\d+(\.\d+)*[a-z]?\s*\)\s*$")
TAG_RE = re.compile(r"^\s*\(\s*[A-Z]?\d+(\.\d+)*[a-z]?\s*\)\s*$")  # a lone "(3)"
TAG_NUM_RE = re.compile(r"\(\s*([A-Z]?\d+(?:\.\d+)*[a-z]?)\s*\)\s*$")  # number inside "(3)"
LINK_NUM_RE = re.compile(r"[A-Z]?\d+(?:\.\d+)*[a-z]?")  # "(4)", "Eq. 4", "2.1."
CITE_NUM_RE = re.compile(r"^[\[\(\s]*(\d{1,3})\b")  # "[12]", "[2,", "3]."
# hyperref names its destinations by type ("cite.key", "equation.2.4", "figure.1", ...).
# When the PDF has such names they are by far the most reliable hint for what a link points at.
NAME_KINDS = (
    ("cite", re.compile(r"^(cite|bib|bibitem|ref|refs)[.:_\-@]", re.I)),
    ("eq", re.compile(r"^(equation|eqn?s?)[.:_\-]", re.I)),
    (
        "float",
        re.compile(
            r"^(figure|fig|table|tab|tbl|algorithm|alg|listing|lstlisting|scheme)[.:_\-]", re.I
        ),
    ),
    (
        "generic",
        re.compile(
            r"^(section|subsection|subsubsection|chapter|appendix|page|item|hfootnote|footnote|"
            r"theorem|lemma|proposition|definition|corollary|remark)([.:_\-]|\d|$)",
            re.I,
        ),
    ),
)
MATH_FONT_RE = re.compile(
    r"(cmmi|cmsy|cmex|cmbsy|msam|msbm|eufm|eusm|eurm|rsfs|stmary|mtmi|mtsy|mtex|"
    r"txmi|txsy|txex|newtxmi|newtxsy|newtxex|math|symbol)",
    re.I,
)
MATH_CHARS = set(
    "\u2211\u222b\u220f\u221a\u2202\u2207\u221e\u2264\u2265\u2248\u2260\u00b1\u00d7"
    "\u2297\u2295\u27e8\u27e9\u2208\u2200\u2203\u2192\u2190\u21d2"
)
REFS_RE = re.compile(
    r"^\s*(\d+\.?|[IVX]+\.?|[A-Z]\.)?\s*(references|reference list|bibliography|"
    r"literature cited|works cited)\s*:?\s*$",
    re.I,
)


# MuPDF text flags for get_text("dict") minus TEXT_PRESERVE_IMAGES: dict mode otherwise copies every
# embedded image's bytes into Python, and lines_of() throws image blocks away anyway.
TEXT_FLAGS = getattr(
    fitz,
    "TEXTFLAGS_TEXT",
    fitz.TEXT_PRESERVE_LIGATURES | fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP,
)
# Words for the cursor: ligatures are spelled out, so a yanked "ﬁ" pastes as "fi".
WORD_FLAGS = (
    getattr(fitz, "TEXTFLAGS_WORDS", fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP)
    & ~fitz.TEXT_PRESERVE_LIGATURES
)


# -------------------------------------------------------------- file access
def file_sig(path):
    """(mtime_ns, size) of a file, or None if it is not there (e.g. latexmk is mid-replace)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def page_sizes(doc):
    """[(width, height)] in pt of every page; loads each page once."""
    out = []
    for i in range(doc.page_count):
        r = doc[i].rect
        out.append((r.width, r.height))
    return out


def read_pdf(path, require_eof=False):
    """Open a PDF from a private in-memory copy.

    MuPDF reads lazily from disk, so a document opened by path would start rendering garbage the
    moment a compile rewrites the file under it.  With require_eof, a file that does not end in
    %%EOF (a compile is still writing it) is rejected instead of being silently 'repaired' into a
    PDF with missing pages.
    """
    with open(path, "rb") as f:
        data = f.read()
    if require_eof and b"%%EOF" not in data[-2048:]:
        raise ValueError("PDF is still being written")
    return fitz.open(stream=data, filetype="pdf")


# ------------------------------------------------------------------- links
@dataclass
class Link:
    page: int  # page the link lives on
    rect: "fitz.Rect"  # link area on that page (pt, top-left origin)
    dpage: int  # destination page
    dest: "fitz.Point"  # destination point on dpage (pt, TOP-LEFT origin, see _named_point)
    text: str  # text under the link ("[12]", "Fig. 3", ...)
    name: str = ""  # PDF named destination, e.g. "cite.gottesman97" (may be empty)
    clip: object = field(default=None, repr=False, compare=False)  # cached (rect, kind) preview


def _union(a, b):
    """Rect union that (unlike Rect | Rect) does not ignore zero-height rects."""
    return fitz.Rect(min(a.x0, b.x0), min(a.y0, b.y0), max(a.x1, b.x1), max(a.y1, b.y1))


def _finite(*vals):
    return all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) < 1e7 for v in vals)


def name_kind(name):
    for kind, rx in NAME_KINDS:
        if rx.match(name or ""):
            return kind
    return None


def _named_point(tm, info):
    """Destination point of a Document.resolve_names() entry, in page space.

    This is THE catch: resolve_names() (and the 'to' PyMuPDF attaches to named links) is in raw
    PDF user space - origin bottom-left, y pointing up - whereas a direct GoTo link from
    Page.get_links() is already in MuPDF page space (origin top-left).  hyperref/LaTeX papers use
    named destinations for everything, so treating these y values as top-left mirrored every
    destination vertically (previews showed the wrong text, Enter jumped to the wrong spot).
    `tm` is the destination page's transformation_matrix (flips y, handles CropBox offsets).
    """
    to = info.get("to")
    if to is None:  # e.g. {"dest": "/FitH 700"} or "/Fit"
        toks = (info.get("dest") or "").split()
        vals = []
        for tk in toks[1:]:
            try:
                vals.append(float(tk))
            except ValueError:
                vals.append(None)  # "null"
        kind = toks[0] if toks else ""
        if kind == "/XYZ" and len(vals) >= 2:
            to = (vals[0], vals[1])
        elif kind in ("/FitH", "/FitBH") and vals:
            to = (None, vals[0])
        elif kind == "/FitR" and len(vals) >= 4:
            to = (vals[0], vals[3])
        else:
            return fitz.Point(0, 0)  # /Fit, /FitV, ...: top of the page
    x, y = to[0], to[1]
    if y is None or not _finite(y):
        return fitz.Point(0, 0)
    x = x if (x is not None and _finite(x)) else 0.0
    return fitz.Point(x, y) * tm


def iter_page_links(doc):
    """Yield the internal links of each page in turn (reading order within a page)."""
    names = None
    tms = {}  # page number -> transformation_matrix

    def tm_of(p):
        if p not in tms:
            tms[p] = doc[p].transformation_matrix
        return tms[p]

    for pno in range(doc.page_count):
        page = doc[pno]
        raw = page.get_links()
        if not raw:
            yield []
            continue
        words = page.get_text("words")  # content-stream order == reading order for LaTeX
        # index word centres by y once, so each link only inspects the words on its own lines
        byy = sorted(((w[1] + w[3]) / 2, i, (w[0] + w[2]) / 2) for i, w in enumerate(words))
        ys = [a[0] for a in byy]
        found = []
        for lk in raw:
            dpage, pt, nm = -1, None, ""
            kind = lk.get("kind")
            if kind == fitz.LINK_GOTO:
                # direct destination: PyMuPDF already reports it in page space (top-left origin)
                dpage, to = lk.get("page", -1), lk.get("to")
                if to is not None and _finite(to[0], to[1]):
                    pt = fitz.Point(to)
            elif kind == fitz.LINK_NAMED:
                nm = lk.get("nameddest") or lk.get("name") or ""
                info = None
                try:
                    if names is None:
                        names = doc.resolve_names()
                    info = names.get(nm) if nm else None
                except Exception:
                    names = names if names is not None else {}
                if info:
                    dpage = info.get("page", -1)
                    if dpage is not None and 0 <= dpage < doc.page_count:
                        pt = _named_point(tm_of(dpage), info)
                elif lk.get("page") is not None and lk.get("to") is not None:
                    # newer PyMuPDF resolves the name itself - same raw PDF space as above
                    dpage = lk["page"]
                    if 0 <= dpage < doc.page_count:
                        pt = _named_point(tm_of(dpage), {"to": tuple(lk["to"])})
            if dpage is None or dpage < 0 or dpage >= doc.page_count:
                continue
            r = fitz.Rect(lk["from"])
            if r.width < 1 or r.height < 1:
                continue
            lo, hi = bisect.bisect_left(ys, r.y0), bisect.bisect_right(ys, r.y1)
            idx = sorted(i for _, i, cx in byy[lo:hi] if r.x0 <= cx <= r.x1)
            toks = [words[i][4] for i in idx]
            key = idx[0] if idx else 10**6 + int(r.y0 * 10)
            if pt is None:
                pt = fitz.Point(0, 0)
            found.append((key, r.x0, Link(pno, r, dpage, pt, " ".join(toks), nm)))
        found.sort(key=lambda a: (a[0], a[1]))
        yield [a[2] for a in found]


def collect_links(doc):
    """All internal links, in reading order (page by page, content-stream order)."""
    return [lk for page_links in iter_page_links(doc) for lk in page_links]


# ------------------------------------------------------------------ viewer
class Viewer(QWidget):
    presenting = False  # presentation mode (p): fullscreen, one slide at a time, size locked
    slide = 0  # the slide on screen while presenting
    _wheel = 0.0  # wheel delta collected towards one slide flip
    _leave_page = None  # page to put back at the top once the window is restored to its size

    def __init__(self, path):
        super().__init__()
        self.path = path
        self._sig = file_sig(path)  # taken first: a change while we read is caught by the watcher
        self.doc = read_pdf(path)
        if self.doc.needs_pass:
            raise SystemExit("Encrypted PDFs are not supported.")
        self.n = self.doc.page_count
        if self.n == 0:
            raise SystemExit("Empty document.")
        self.sizes = page_sizes(self.doc)

        self.zoom = 1.0
        self.sx = self.sy = 0.0
        self.fit = "w"
        self.invert = False
        self.cache = OrderedDict()
        self._lines = {}
        self._mathflag = {}
        self._cols = {}
        self._refs = None
        self._refs_done = False

        self._links = []
        self._link_iter = iter_page_links(self.doc)
        QTimer.singleShot(0, self._pump_links)
        self.sel = -1
        self.sel_active = False
        self.preview = None  # (QPixmap, logical_w, logical_h)
        self.preview_kind = ""  # what the preview shows: cite / eq / float / generic
        self.history = []
        self.num = ""
        self.num_timer = QTimer(self)
        self.num_timer.setSingleShot(True)
        self.num_timer.timeout.connect(self.commit_number)

        self.search = None  # PageSearch while a search is active
        self.help = False  # the help screen (backtick) is showing
        self._toc = None  # [(level, title, page, (x, y) | None)], loaded when c is first pressed
        self.toc_open = False
        self.toc_sel = self.toc_top = 0  # selected entry, first entry on screen
        QTimer.singleShot(0, self._warm_help)  # load its font before the first backtick
        self.s_cur = None  # (page, index) of the match we are on
        self._s_wrapped = False
        self._bar = SearchBar(self)
        self._bar.submitted.connect(self._submit_search)
        self._bar.cancelled.connect(self.close_search)

        self.page_text = PageText(self.doc, WORD_FLAGS)
        self.cursor = None  # (page, word) of the word cursor (v); None when it is not shown
        self.anchor = None  # the other end of the selection while selecting (v / V in the cursor)
        self.linewise = False  # the selection is whole lines (V)
        self._want = 0.0  # x that j / k keep to, from the left edge of the column (vim's curswant)
        self._pending = ""  # "i" / "a" typed while selecting: waiting for s or w
        self.flash = ""  # a short message in the status line
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._end_flash)
        self._sync = None  # (page, [boxes]) a forward search highlights for a moment
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._end_sync)
        self._ipc = None  # (socket, path, notifier): forward searches for this PDF arrive here

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setWindowTitle(os.path.basename(path))
        self.resize(900, 1000)
        self.tops = []
        self.relayout()
        self.apply_fit()
        self._restore_position()
        self.tree_sitter = PdfTreeSitter(self)
        self._init_watch()
        self._listen()

    def open_pdf(self, path):
        """Replace the current PDF in this window, preserving the viewer instance."""
        path = os.path.abspath(os.path.expanduser(path))
        if path == os.path.abspath(self.path):
            return
        new_sig = file_sig(path)
        new_doc = read_pdf(path)
        if new_doc.needs_pass:
            new_doc.close()
            print("kpdf: encrypted PDFs are not supported", file=sys.stderr)
            return
        if new_doc.page_count == 0:
            new_doc.close()
            print("kpdf: empty document", file=sys.stderr)
            return

        self._save_position()
        old_doc = self.doc
        self.doc = new_doc
        self.path = path
        self._sig = new_sig
        self.n = self.doc.page_count
        self.sizes = page_sizes(self.doc)
        self.zoom = 1.0
        self.sx = self.sy = 0.0
        self.fit = "w"
        self.invert = False
        self.cache.clear()
        self._lines.clear()
        self._mathflag.clear()
        self._cols.clear()
        self._refs = None
        self._refs_done = False
        self.__dict__.pop("_two", None)
        self._links = []
        self._link_iter = iter_page_links(self.doc)
        QTimer.singleShot(0, self._pump_links)
        self.sel = -1
        self.close_preview()
        self._toc = None
        self.toc_open = False
        self.history.clear()
        self.num = ""
        self.num_timer.stop()
        self.close_search()
        self.leave_cursor()
        self.page_text = PageText(self.doc, WORD_FLAGS)
        self.help = False
        self._s_wrapped = False
        self.setWindowTitle(os.path.basename(path))
        self.relayout()
        self.apply_fit()
        self._restore_position()
        old_doc.close()
        self._watch_path()
        self._sync = None
        self._listen()
        if hasattr(self, "tree_sitter"):
            self.tree_sitter.refresh()
        self.update()

    # ---- live reload: latexmk / vimtex rewrite the PDF, we notice and swap the new copy in
    def _init_watch(self):
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_pdf_event)
        self._watcher.directoryChanged.connect(self._on_pdf_event)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.timeout.connect(self._check_reload)
        self._pending_sig = None  # signature seen at the previous look (still changing if it moves)
        self._reload_tries = 0
        self._watch_path()

    def _watch_path(self):
        """Watch the PDF and its folder.  The folder catches a compile that replaces the file
        (rename / delete + create), which silently drops a file-only watch."""
        w = self._watcher
        old = w.files() + w.directories()
        if old:
            w.removePaths(old)
        p = os.path.abspath(self.path)
        w.addPath(os.path.dirname(p))
        w.addPath(p)
        self._pending_sig = None

    def _on_pdf_event(self, _path=""):
        p = os.path.abspath(self.path)
        if p not in self._watcher.files() and os.path.exists(p):
            self._watcher.addPath(p)  # the file was replaced: watch the new one
        self._reload_tries = 0
        self._reload_timer.start(RELOAD_DEBOUNCE_MS)  # restarts: one check per burst of events

    def _retry_reload(self):
        self._reload_tries += 1
        if self._reload_tries < RELOAD_MAX_TRIES:
            self._reload_timer.start(RELOAD_RETRY_MS)
        else:
            self._pending_sig = None
            print("kpdf: gave up waiting for the PDF to become readable", file=sys.stderr)

    def _check_reload(self):
        sig = file_sig(self.path)
        if sig is None or sig == self._sig:
            self._pending_sig = None  # gone for a moment, or nothing new; the next event retries
            return
        if sig != self._pending_sig:  # still changing: reload once two looks in a row agree
            self._pending_sig = sig
            self._retry_reload()
            return
        try:
            new_doc = read_pdf(self.path, require_eof=True)
            if file_sig(self.path) != sig:  # modified while we were reading it
                new_doc.close()
                raise ValueError("PDF changed while reading")
        except Exception:
            self._retry_reload()
            return
        self._pending_sig = None
        self._sig = sig
        self.reload_document(new_doc)

    def reload_document(self, new_doc):
        """Swap in a freshly compiled copy of the same PDF, keeping the view where it was."""
        if new_doc.needs_pass or new_doc.page_count == 0:
            new_doc.close()
            return
        # anchor on the page and the fraction of it at the window centre, as _save_position does
        cy = self.sy + self.height() / 2
        anchor = self.page_at(cy)
        frac = (cy - self.tops[anchor]) / (self.sizes[anchor][1] * self.zoom)

        at = None  # where the cursor was: it is put back on the nearest word of the new copy
        if self.cursor is not None:
            x0, y0, x1, y1, _ = self.page_text.word(self.cursor)
            at = (self.cursor[0], (x0 + x1) / 2, (y0 + y1) / 2)

        old_doc, old_sizes = self.doc, self.sizes
        self.doc = new_doc
        self.n = new_doc.page_count
        self.sizes = page_sizes(new_doc)
        self.cache.clear()
        self._lines.clear()
        self._mathflag.clear()
        self._cols.clear()
        self._refs = None
        self._refs_done = False
        self.__dict__.pop("_two", None)  # the cached one/two-column verdict
        self._links = []
        self._link_iter = iter_page_links(self.doc)
        QTimer.singleShot(0, self._pump_links)
        self.sel = -1  # link indices mean nothing in the new document
        self._toc = None  # re-read (and the selection clamped) the next time it is shown
        self.close_preview()
        self.page_text = PageText(self.doc, WORD_FLAGS)
        if at is not None:
            pno = min(at[0], self.n - 1)
            k = self.page_text.word_at(pno, at[1], at[2])
            self.anchor = None  # the other end's index means nothing in the new copy
            if k is None:
                self.leave_cursor()
            else:
                self._place_cursor((pno, k))

        if self.presenting:
            self.slide = min(self.slide, self.n - 1)
            self.show_slide(self.slide, push=False)
        else:
            self.relayout()
            i = min(anchor, self.n - 1)
            self.sy = self.tops[i] + frac * self.sizes[i][1] * self.zoom - self.height() / 2
            self.clamp()
            if self.fit in ("w", "s") and self.sizes != old_sizes:
                self.apply_fit()  # page size changed: refit, otherwise leave the zoom alone

        if self.search is not None:  # the old engine holds the old document: search again
            needle = self.search.needle
            self.search = PageSearch(self.doc, needle)
            self.s_cur = None
            self._s_wrapped = False
            QTimer.singleShot(0, lambda s=self.search: self._pump_search(s))
        old_doc.close()
        self.update()

    # ---- resume position (see state.py): three numbers per PDF, saved on close
    def _restore_position(self):
        pos = state.load(self.path)
        if pos is None:
            return
        if pos.fit in ("w", "s"):
            self.fit = pos.fit
            self.apply_fit()
        else:
            self.fit = None
            self.set_zoom(float(pos.fit))
        i = min(pos.page, self.n - 1)
        # the middle of the window is the anchor, exactly as in set_zoom()
        self.sy = self.tops[i] + pos.frac * self.sizes[i][1] * self.zoom - self.height() / 2
        self.clamp()
        self.update()

    def _save_position(self):
        cy = self.sy + self.height() / 2
        i = self.page_at(cy)
        frac = (cy - self.tops[i]) / (self.sizes[i][1] * self.zoom)
        fit = self.fit or f"{self.zoom:.3f}"
        state.save(self.path, state.Position(i, min(max(frac, 0.0), 1.0), fit))

    def closeEvent(self, e):
        if self.presenting:
            self._leave_presentation(restore_window=False)  # so the saved position is a normal one
        self._save_position()
        self._unlisten()
        super().closeEvent(e)

    # ---- help screen (helptext.py says what is on it, helpview.py draws it
    def _warm_help(self):
        help_layout(self.width(), self.height())

    def _toggle_help(self):
        self.help = not self.help
        if self.help:
            self._bar.hide()  # the search box would sit on top of the dimmed screen
        elif self.search is not None:
            self._bar.show()
        self.update()

    # ---- table of contents (c): a panel on the left, the PDF's own outline
    @staticmethod
    def _toc_point(dest):
        """(x, y) an outline entry points at in raw PDF user space (y up), or None.

        get_toc() resolves LaTeX's named destinations like resolve_names() does, so the y is
        flipped into page space by _named_point() when the entry is followed."""
        if not isinstance(dest, dict):
            return None
        to = dest.get("to")
        if to is not None and _finite(to[0], to[1]):
            return (float(to[0]), float(to[1]))
        m = TOC_NAME_RE.search(str(dest.get("name") or ""))
        if m and _finite(float(m.group(1)), float(m.group(2))):
            return (float(m.group(1)), float(m.group(2)))
        return None

    def toc_entries(self):
        """[(level, title, page, (x, y) | None)]; page is 0-based, -1 if it is not in this PDF."""
        if self._toc is None:
            try:
                raw = self.doc.get_toc(simple=False)
            except Exception:  # a damaged outline must not take the viewer down
                raw = []
            self._toc = [
                (
                    max(int(lvl), 1),
                    " ".join(str(title).split()) or "-",
                    page - 1 if 1 <= page <= self.n else -1,
                    self._toc_point(dest),
                )
                for lvl, title, page, dest in raw
            ]
            self.toc_sel = min(self.toc_sel, max(len(self._toc) - 1, 0))
        return self._toc

    def _toc_geom(self):
        """(font, metrics, row height, rows that fit, panel width)."""
        font = QFont("monospace", 10)
        fm = QFontMetrics(font)
        row_h = fm.lineSpacing() + 4
        w = int(min(max(self.width() * TOC_FRAC, TOC_MIN_W), TOC_MAX_W, self.width()))
        rows = max((self.height() - 22 - 2 * row_h) // row_h, 1)  # header above, status line below
        return font, fm, row_h, rows, w

    def _toc_clamp(self, rows):
        n = len(self.toc_entries())
        self.toc_sel = min(max(self.toc_sel, 0), max(n - 1, 0))
        if self.toc_sel < self.toc_top:
            self.toc_top = self.toc_sel
        elif self.toc_sel >= self.toc_top + rows:
            self.toc_top = self.toc_sel - rows + 1
        self.toc_top = min(max(self.toc_top, 0), max(n - rows, 0))

    def toggle_toc(self):
        if self.presenting:  # like the hotbar: not while presenting
            return
        if self.toc_open:
            self._toc_close()
        else:
            self.close_preview()
            entries = self.toc_entries()
            here = self.current_page()  # start on the section being read
            self.toc_sel = max((i for i, e in enumerate(entries) if 0 <= e[2] <= here), default=0)
            rows = self._toc_geom()[3]
            self.toc_top = max(self.toc_sel - rows // 2, 0)
            self._toc_clamp(rows)
            self.toc_open = True
        self.update()

    def _toc_close(self):
        self.toc_open = False
        self._drop_number()  # a pending entry number must not fire as a page number later

    def _toc_select(self, i):
        """Highlight entry i (0-based) without leaving the panel; centred if it was off screen."""
        n = len(self.toc_entries())
        rows = self._toc_geom()[3]
        self.toc_sel = min(max(i, 0), max(n - 1, 0))
        if not self.toc_top <= self.toc_sel < self.toc_top + rows:
            self.toc_top = max(self.toc_sel - rows // 2, 0)
        self._toc_clamp(rows)

    def _toc_go(self):
        entries = self.toc_entries()
        if not entries:
            return
        _, _, pno, pt = entries[self.toc_sel]
        if pno < 0:  # points outside this document: nothing to jump to
            return
        self.push_history()  # Backspace / Ctrl-o come back to where you were
        self._toc_close()
        self.close_preview()
        top = self.tops[pno]
        if pt is None:
            self.sy = top
        else:
            y = _named_point(self.doc[pno].transformation_matrix, {"to": pt}).y
            y = min(max(y, 0.0), self.sizes[pno][1])
            self.sy = max(top, top + y * self.zoom - 0.2 * self.height())  # never above the page
        self.clamp()
        self.update()

    def _toc_key(self, k, m, t):
        """Keys while the panel is open (it is modal). False = not ours: quit / help still work."""
        K = Qt.Key
        if t in ("q", "`") or k == K.Key_QuoteLeft:
            return False
        ctrl = bool(m & Qt.KeyboardModifier.ControlModifier)
        if ctrl and k == K.Key_Q:
            return False
        rows = self._toc_geom()[3]
        if not ctrl and len(t) == 1 and t in "0123456789":
            if self.toc_entries():  # an empty outline has nothing to number
                self.feed_digit(t)  # same buffer as page numbers; selects, never jumps
            return True
        if self.num and k not in (K.Key_Escape, K.Key_Return, K.Key_Enter):
            self.commit_number()  # any other key first settles the number typed so far
        if k in (K.Key_Return, K.Key_Enter):
            if self.num:
                self.commit_number()  # Enter on a half-typed number only selects: Enter again goes
            else:
                self._toc_go()
        elif k == K.Key_Escape:
            if self.num:
                self._drop_number()  # cancel the half-typed number, keep the panel open
            else:
                self._toc_close()
        elif t == "c":
            self._toc_close()
        elif t == "j" or k == K.Key_Down:
            self.toc_sel += 1
        elif t == "k" or k == K.Key_Up:
            self.toc_sel -= 1
        elif k == K.Key_PageDown:
            self.toc_sel += rows
        elif k == K.Key_PageUp:
            self.toc_sel -= rows
        self._toc_clamp(rows)
        self.update()
        return True

    def _draw_toc(self, p):
        entries = self.toc_entries()
        font, fm, row_h, rows, w = self._toc_geom()
        self._toc_clamp(rows)
        left, right = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight
        mid = Qt.AlignmentFlag.AlignVCenter
        p.save()
        p.setFont(font)
        p.fillRect(QRectF(0, 0, w, self.height()), TOC_BG)
        p.setPen(QPen(ACCENT, 1))
        p.drawLine(QPointF(w - 0.5, 0), QPointF(w - 0.5, self.height()))
        p.setPen(ACCENT)
        p.drawText(QRectF(10, 0, w - 20, row_h), mid | left, "contents")
        if not entries:
            p.setPen(TOC_DIM)
            p.drawText(QRectF(10, row_h, w - 20, row_h), mid | left, "no table of contents")
        else:
            count = f"{self.toc_sel + 1}/{len(entries)}"
            p.drawText(QRectF(10, 0, w - 20, row_h), mid | right, count)
            cw = fm.horizontalAdvance("M")
            pw = fm.horizontalAdvance("0" * len(str(self.n)))  # page-number column
            num_font = QFont(font)  # entry numbers are italic: never mistaken for page numbers
            num_font.setItalic(True)
            nw = QFontMetrics(num_font).horizontalAdvance("0" * len(str(len(entries))))
            y = float(row_h)
            for i in range(self.toc_top, min(self.toc_top + rows, len(entries))):
                lvl, title, pno, _ = entries[i]
                if i == self.toc_sel:
                    p.fillRect(QRectF(0, y, w - 1, row_h), TOC_SEL)
                p.setPen(TOC_DIM)  # the number you type to select this entry
                p.setFont(num_font)
                p.drawText(QRectF(10, y, nw, row_h), mid | right, str(i + 1))
                p.setFont(font)
                p.setPen(TOC_FG if pno >= 0 else TOC_DIM)
                indent = 10 + nw + 8 + (lvl - 1) * 2 * cw
                avail = max(w - indent - pw - 20, 20)
                text = fm.elidedText(title, Qt.TextElideMode.ElideRight, int(avail))
                p.drawText(QRectF(indent, y, avail, row_h), mid | left, text)
                if pno >= 0:
                    p.drawText(QRectF(w - pw - 10, y, pw, row_h), mid | right, str(pno + 1))
                y += row_h
        p.restore()

    # ---- presentation mode (p): zen / fullscreen, one slide at a time, nothing to resize
    def toggle_presentation(self):
        if self.presenting:
            self._leave_presentation()
        else:
            self._enter_presentation()

    def _enter_presentation(self):
        hotbar = getattr(self, "tree_sitter", None)
        if hotbar is not None and hotbar.isVisible():
            hotbar.hide()  # the PDF hotbar is not available while presenting
            self.setFocus()
        self.leave_cursor()  # the slide is never scrolled, so there is no room for a cursor
        self._pres_saved = (self.fit, self.zoom, self.history, self.isMaximized())
        self.history = []  # while presenting, history is a list of slide numbers
        self.close_preview()
        self.slide = self.current_page()
        self.presenting = True
        self.fit = "p"
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.showFullScreen()
        self.show_slide(self.slide, push=False)  # the resize that follows refits to the real size

    def _leave_presentation(self, restore_window=True):
        fit, zoom, history, was_maximized = self._pres_saved
        page = self.slide
        self.presenting = False
        self.history = history
        self.close_preview()
        self.unsetCursor()
        if restore_window:
            if was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        self.fit = fit
        if fit:
            self.apply_fit()
        else:
            self.zoom = zoom
            self.relayout()
        self.goto_page(page, push=False)
        if restore_window:
            # the window is resized a moment later and a resize re-anchors on the window centre,
            # so put the page back at the top again then (for a short while only)
            self._leave_page = page
            QTimer.singleShot(500, self._forget_leave_page)

    def _forget_leave_page(self):
        self._leave_page = None

    def _slide_zoom(self, i):
        pw, ph = self.sizes[i]
        return min(self.width() / pw, self.height() / ph)

    def show_slide(self, i, push=True):
        i = min(max(i, 0), self.n - 1)
        if push and i != self.slide:
            self.push_history()
        self.close_preview()
        self.slide = i
        self.zoom = self._slide_zoom(i)
        self.relayout()
        self.update()

    def _presentation_key(self, k, t, shift):
        """Keys that mean something else while presenting. True = handled here."""
        K = Qt.Key
        if (
            t in ("j", "l", "J")
            or k in (K.Key_PageDown, K.Key_Right, K.Key_Down)
            or (k == K.Key_Space and not shift)
        ):
            self.show_slide(self.slide + 1, push=False)
        elif (
            t in ("k", "h", "K")
            or k in (K.Key_PageUp, K.Key_Left, K.Key_Up)
            or (k == K.Key_Space and shift)
        ):
            self.show_slide(self.slide - 1, push=False)
        elif t in ("w", "s", "+", "=", "-"):
            pass  # the size is locked while presenting
        else:
            return False
        return True

    # ---- text search (search.py has the engine, searchbar.py the box at the top right)
    def close_search(self):
        self.search = None
        self.s_cur = None
        self._bar.hide()
        self.setFocus()
        self.update()

    def _submit_search(self, text):
        self.setFocus()  # n / N work straight away; f goes back to the box
        text = text.strip()
        if not text:
            self.close_search()
        elif self.search is not None and self.search.needle == text:
            self.search_step(True)  # Enter on an unchanged word = next match
        else:
            self.search = PageSearch(self.doc, text)
            self.s_cur = None
            QTimer.singleShot(0, lambda s=self.search: self._pump_search(s))
            hit = self._locate_from_view(True)
            if hit is None:
                self._bar.set_info("no matches", ok=False)
                self.update()
            else:
                self.push_history()  # Backspace returns to where the search started
                self._show_hit(*hit)

    def _pump_search(self, s):
        """Count the matches page by page in idle time, for the 3/12 in the box."""
        if s is not self.search:
            return
        more = s.scan_next()
        if not more or s.counted % 16 == 0:
            self._update_search_info()
        if more:
            QTimer.singleShot(0, lambda: self._pump_search(s))

    def _locate_from_view(self, forward):
        if self.presenting:
            return self.search.locate(self.slide, 0.0, forward)
        p = self.page_at(self.sy)
        return self.search.locate(p, max(0.0, (self.sy - self.tops[p]) / self.zoom), forward)

    def _hit_view_rect(self, page, idx):
        r = self.search.rects(page)[idx]
        z = self.zoom
        return QRectF(
            self.page_x(page) + r.x0 * z,
            self.tops[page] + r.y0 * z - self.sy,
            r.width * z,
            r.height * z,
        )

    def search_step(self, forward):
        s = self.search
        if s is None:
            return
        cur = self.s_cur
        v = self._hit_view_rect(*cur) if cur is not None else None
        if v is not None and v.bottom() > 0 and v.top() < self.height():
            hit = s.step(cur[0], cur[1], forward)  # carry on from the match we are looking at
        else:
            hit = self._locate_from_view(forward)  # we scrolled away: search from where we are
        if hit is None:
            self._bar.set_info("no matches", ok=False)
        else:
            self._show_hit(*hit)

    def _show_hit(self, page, idx, wrapped=False):
        if self.presenting:
            self.show_slide(page, push=False)
        r = self.search.rects(page)[idx]
        z, h = self.zoom, self.height()
        top, bottom = self.tops[page] + r.y0 * z, self.tops[page] + r.y1 * z
        if top < self.sy + 0.15 * h or bottom > self.sy + 0.85 * h:  # not comfortably in view
            self.sy = (top + bottom) / 2 - h / 2
        x0 = self.page_x(page) + r.x0 * z
        x1 = self.page_x(page) + r.x1 * z
        if x0 < 0 or x1 > self.width():
            self.sx += (x0 + x1) / 2 - self.width() / 2
        self.s_cur = (page, idx)
        self._s_wrapped = wrapped
        if self.cursor is not None:  # with the cursor shown, n / N carry it to the match
            self._place_cursor(self._word_at_hit(page, idx))
        self.close_preview()
        self.clamp()
        self.update()
        self._update_search_info()

    def _update_search_info(self):
        s = self.search
        if s is None:
            return
        if s.done and s.total == 0:
            self._bar.set_info("no matches", ok=False)
            return
        total = f"{s.total}" if s.done else f"{s.total}+"
        n = s.ordinal(*self.s_cur) if self.s_cur is not None else None
        text = f"{n}/{total}" if n else total
        self._bar.set_info(text + (" wrapped" if self._s_wrapped else ""))

    def _draw_hits(self, p, i, x, y):
        z = self.zoom
        for k, r in enumerate(self.search.rects(i)):
            box = QRectF(x + r.x0 * z, y + r.y0 * z, r.width * z, r.height * z)
            if self.s_cur == (i, k):
                p.fillRect(box, HIT_CUR)
                p.setPen(QPen(ACCENT, 1.5))
                p.drawRect(box)
            else:
                p.fillRect(box, HIT)

    # ---- word cursor (v): a vim-style cursor on the text; v / V select from it, y yanks
    def _word_view_rect(self, pno, w):
        z = self.zoom
        return QRectF(
            self.page_x(pno) + w[0] * z,
            self.tops[pno] + w[1] * z - self.sy,
            (w[2] - w[0]) * z,
            (w[3] - w[1]) * z,
        )

    def _on_screen(self, pno, w):
        r = self._word_view_rect(pno, w)
        return r.top() >= 0 and r.bottom() <= self.height()

    def _first_on_screen(self):
        """The first word, in reading order, that is wholly on screen; None if there is none."""
        pno = self.page_at(self.sy)
        while pno < self.n and self.tops[pno] - self.sy < self.height():
            for k, w in enumerate(self.page_text.words(pno)):
                if self._on_screen(pno, w):
                    return (pno, k)
            pno += 1
        return None

    def _word_at_hit(self, page, idx):
        r = self.search.rects(page)[idx]
        k = self.page_text.word_at(page, r.x0 + min(1.0, r.width / 2), (r.y0 + r.y1) / 2)
        return None if k is None else (page, k)

    def enter_cursor(self, linewise=None):
        """Show the cursor: on the search match in view, else on the first word on screen.
        With linewise True / False a selection (V / v) starts right away."""
        if self.presenting:
            return
        pos = None
        if self.search is not None and self.s_cur is not None:
            v = self._hit_view_rect(*self.s_cur)
            if v.top() >= 0 and v.bottom() <= self.height():
                pos = self._word_at_hit(*self.s_cur)
        pos = pos or self._first_on_screen()
        if pos is None:
            self.say("no text here")
            return
        self.close_preview()
        self.cursor, self.anchor, self._pending = pos, None, ""
        self._want = self.page_text.want(pos)
        if linewise is not None:
            self.anchor, self.linewise = pos, linewise
        self.update()

    def leave_cursor(self):
        self.cursor = self.anchor = None
        self._pending = ""
        self.update()

    def _place_cursor(self, pos):
        """Put the cursor on a word without scrolling (None: leave it where it is)."""
        if pos is not None:
            self.cursor = pos
            self._want = self.page_text.want(pos)

    def _move_cursor(self, pos, keep_want=False):
        if pos is None:
            return
        want = self._want
        self._place_cursor(pos)
        if keep_want:
            self._want = want
        self._reveal_cursor()

    def _reveal_cursor(self):
        """Scroll as little as keeps the cursor clear of the window edges (vim's scrolloff);
        a word that was out of sight altogether is brought to the middle instead."""
        r = self._word_view_rect(self.cursor[0], self.page_text.word(self.cursor))
        vh, vw = self.height(), self.width()
        margin = min(0.15 * vh, 4 * r.height())
        if r.bottom() < 0 or r.top() > vh:
            self.sy += r.center().y() - vh / 2
        elif r.top() < margin:
            self.sy -= margin - r.top()
        elif r.bottom() > vh - margin:
            self.sy += r.bottom() - (vh - margin)
        if r.left() < 0 or r.right() > vw:
            self.sx += r.center().x() - vw / 2
        self.clamp()

    def _cursor_follow_view(self):
        """After the view moved under it (Ctrl-d, a page jump, the wheel ...), bring the cursor
        back on screen, as vim does.  While selecting, this extends the selection."""
        if self.cursor is None or self._on_screen(self.cursor[0], self.page_text.word(self.cursor)):
            return
        self._place_cursor(self._first_on_screen())

    def selection(self):
        """(first, last) word of the selection, both included, or None."""
        if self.cursor is None or self.anchor is None:
            return None
        lo, hi = sorted((self.anchor, self.cursor))
        if self.linewise:
            lo, hi = self.page_text.row_edge(lo, False), self.page_text.row_edge(hi, True)
        return lo, hi

    def _visual(self, linewise):
        if self.anchor is not None and self.linewise == linewise:
            self.anchor = None  # v while selecting words (V while selecting lines) stops
        else:
            if self.anchor is None:
                self.anchor = self.cursor
            self.linewise = linewise

    def _select_object(self, obj):
        """is / as: the sentence the cursor is in; iw / aw: the word."""
        if obj == "s":
            lo = self.page_text.sentence_start(self.cursor)
            hi = self.page_text.sentence_end(self.cursor)
        else:
            lo = hi = self.cursor
        self.anchor, self.linewise = lo, False
        self._move_cursor(hi)

    def yank(self):
        """Copy the selection (or the word under the cursor) to the clipboard; as in vim, the
        selection ends and the cursor goes to its start."""
        sel = self.selection()
        lo, hi = sel or (self.cursor, self.cursor)
        lines = sel is not None and self.linewise
        text = self.page_text.text(lo, hi, linewise=lines)
        cb = QApplication.clipboard()
        cb.setText(text)
        if cb.supportsSelection():  # X11 / Wayland primary selection: middle-click pastes it too
            cb.setText(text, QClipboard.Mode.Selection)
        n = text.count("\n") + 1 if lines else len(text.split())
        self.say(f"yanked {n} {'line' if lines else 'word'}{'s' if n != 1 else ''}")
        if sel is not None:
            self.anchor = None
            self._move_cursor(lo)

    def say(self, msg):
        self.flash = msg
        self._flash_timer.start(FLASH_MS)
        self.update()

    def _end_flash(self):
        self.flash = ""
        self.update()

    def _cursor_key(self, k, t):
        """Keys while the cursor is shown.  False = not ours: scrolling, zoom, search, links and
        the rest keep working, and the cursor follows the view."""
        K = Qt.Key
        if self._pending:  # i / a typed while selecting: a text object
            self._pending = ""
            if t in ("s", "w"):
                self._select_object(t)
            self.update()
            return True  # anything else just cancels it, as in vim
        if self.cursor is None:
            return False
        motion = t in ("h", "l", "w", "b", "e", "j", "k", "0", "^", "$", "(", ")") or k in (
            K.Key_Left,
            K.Key_Right,
            K.Key_Up,
            K.Key_Down,
            K.Key_Home,
            K.Key_End,
        )
        if motion:
            self._cursor_follow_view()  # moved away (wheel, a typed page number): start from here
        pt, cur = self.page_text, self.cursor
        if t in ("l", "w", "e") or k == K.Key_Right:
            self._move_cursor(pt.step(cur, 1))
        elif t in ("h", "b") or k == K.Key_Left:
            self._move_cursor(pt.step(cur, -1))
        elif t == "j" or k == K.Key_Down:
            self._move_cursor(pt.row_step(cur, 1, self._want), keep_want=True)
        elif t == "k" or k == K.Key_Up:
            self._move_cursor(pt.row_step(cur, -1, self._want), keep_want=True)
        elif t in ("0", "^") or k == K.Key_Home:
            self._move_cursor(pt.row_edge(cur, False))
        elif t == "$" or k == K.Key_End:
            self._move_cursor(pt.row_edge(cur, True))
        elif t == ")":
            self._move_cursor(pt.sentence_step(cur, 1))
        elif t == "(":
            self._move_cursor(pt.sentence_step(cur, -1))
        elif t == "v":
            self._visual(False)
        elif t == "V":
            self._visual(True)
        elif t == "o" and self.anchor is not None:
            self.anchor, self.cursor = self.cursor, self.anchor
            self._move_cursor(self.cursor)
        elif t in ("i", "a") and self.anchor is not None:
            self._pending = t
        elif t == "y":
            self.yank()
        elif k == K.Key_Escape and not (self.sel_active or self.num):
            if self.anchor is not None:
                self.anchor = None  # first Esc ends the selection, the next hides the cursor
            else:
                self.leave_cursor()
        else:
            return False
        self.update()
        return True

    def _draw_cursor(self, p, i, x, y):
        z = self.zoom

        def box(r):
            return QRectF(x + r[0] * z, y + r[1] * z, (r[2] - r[0]) * z, (r[3] - r[1]) * z)

        sel = self.selection()
        if sel is not None and sel[0][0] <= i <= sel[1][0]:
            (p0, a), (p1, b) = sel
            a = a if p0 == i else 0
            b = b + 1 if p1 == i else len(self.page_text.words(i))
            for r in self.page_text.rects(i, a, b):
                p.fillRect(box(r).adjusted(-1.5, -1, 1.5, 1), SELECTION)
        if self.cursor[0] == i:
            r = box(self.page_text.word(self.cursor)).adjusted(-1.5, -1, 1.5, 1)
            p.fillRect(r, CURSOR_FILL)
            p.setPen(QPen(ACCENT, 1.5))
            p.drawRect(r)

    # ---- SyncTeX (synctex.py): vimtex's \lv arrives over a socket, E goes back to the source
    def _listen(self):
        """Take the forward searches for the open PDF: vimtex's \\lv runs another kpdf, which hands
        its request over the socket and exits."""
        self._unlisten()
        got = synctex.listen(self.path)
        if got is not None:
            notifier = QSocketNotifier(got[0].fileno(), QSocketNotifier.Type.Read, self)
            notifier.activated.connect(self._on_ipc)
            self._ipc = (*got, notifier)

    def _unlisten(self):
        if self._ipc is not None:
            sock, path, notifier = self._ipc
            self._ipc = None
            notifier.setEnabled(False)
            notifier.deleteLater()
            synctex.close((sock, path))

    def _on_ipc(self, *_):
        if self._ipc is not None:
            spec = synctex.receive(self._ipc[0])
            if spec:
                self.forward_search(spec)

    def forward_search(self, spec):
        """Show what a source line ('LINE:COL:FILE.tex') produced: scroll to it and flash it."""
        try:
            line, col, tex = synctex.parse_spec(spec)
            found = synctex.view(self.path, line, col, tex)
        except ValueError:
            self.say(f"synctex: bad request {spec[:40]!r}")
            return
        except synctex.Unavailable as ex:
            self.say(str(ex))
            return
        page = found[0][0]
        if page >= self.n:  # the PDF on screen is older than the synctex file: a reload is coming
            self.say(f"synctex: page {page + 1} is not in this PDF yet")
            return
        boxes = [b for p, b in found if p == page]
        first = min(boxes, key=lambda b: b[1])  # synctex does not sort them
        if self.presenting:
            self.show_slide(page)
        else:
            z, h = self.zoom, self.height()
            top, bottom = self.tops[page] + first[1] * z, self.tops[page] + first[3] * z
            if top < self.sy + 0.15 * h or bottom > self.sy + 0.85 * h:  # not comfortably in view
                self.push_history()  # Backspace comes back
                self.close_preview()
                self.sy = (top + bottom) / 2 - h / 2
            x0, x1 = self.page_x(page) + first[0] * z, self.page_x(page) + first[2] * z
            if x0 < 0 or x1 > self.width():
                self.sx += (x0 + x1) / 2 - self.width() / 2
            self.clamp()
        if self.cursor is not None:  # with the cursor shown, it goes there too (as n / N do)
            k = self.page_text.word_at(page, first[0] + 1, (first[1] + first[3]) / 2)
            self._place_cursor(None if k is None else (page, k))
            self._cursor_follow_view()
        self._sync = (page, boxes)
        self._sync_timer.start(SYNC_MS)
        self.update()

    def _end_sync(self):
        self._sync = None
        self.update()

    def _draw_sync(self, p, x, y):
        z = self.zoom
        for x0, y0, x1, y1 in self._sync[1]:
            r = QRectF(x + x0 * z, y + y0 * z, (x1 - x0) * z, (y1 - y0) * z)
            p.fillRect(r.adjusted(-2, -1, 2, 1), SYNC)

    def inverse_search(self):
        """E: open the source line of the word under the cursor (else the first word on screen)."""
        pos = self.cursor or self._first_on_screen()
        if pos is None:
            self.say("no text here")
            return
        x0, y0, x1, y1, _ = self.page_text.word(pos)
        try:
            src = synctex.edit(self.path, pos[0], (x0 + x1) / 2, (y0 + y1) / 2)
            argv = synctex.editor_argv(src)
        except synctex.Unavailable as ex:
            self.say(str(ex))
            return
        ok, _ = QProcess.startDetached(argv[0], argv[1:])
        self.say(f"{os.path.basename(src.input)}:{src.line}" if ok else f"cannot run {argv[0]}")

    # ---- links are collected lazily: the window shows first, pages are scanned in idle time
    def _pump_links(self):
        if self._link_iter is None:
            return
        try:
            self._links.extend(next(self._link_iter))
        except StopIteration:
            self._link_iter = None
            return
        QTimer.singleShot(0, self._pump_links)

    @property
    def links(self):
        if self._link_iter is not None:  # link navigation needs the full list now
            for page_links in self._link_iter:
                self._links.extend(page_links)
            self._link_iter = None
        return self._links

    # Tab must reach keyPressEvent instead of moving focus
    def focusNextPrevChild(self, nxt):
        return False

    # ------------------------------------------------------------- layout
    def relayout(self):
        y = float(GAP)
        self.tops = []
        for _, h in self.sizes:
            self.tops.append(y)
            y += h * self.zoom + GAP
        self.total_h = y
        maxw = max(w for w, _ in self.sizes)
        self.content_w = max(maxw * self.zoom + 2 * GAP, self.width())
        self.clamp()

    def clamp(self):
        if self.presenting:  # nothing scrolls: the slide always sits centred in the window
            i = self.slide
            self.sy = self.tops[i] - (self.height() - self.sizes[i][1] * self.zoom) / 2
            self.sx = (self.content_w - self.width()) / 2
            return
        self.sy = min(max(self.sy, 0.0), max(0.0, self.total_h - self.height()))
        self.sx = min(max(self.sx, 0.0), max(0.0, self.content_w - self.width()))

    def page_at(self, y):
        i = bisect.bisect_right(self.tops, y) - 1
        return min(max(i, 0), self.n - 1)

    def current_page(self):
        return self.page_at(self.sy + self.height() / 2)

    def page_x(self, i):
        return (self.content_w - self.sizes[i][0] * self.zoom) / 2 - self.sx

    def link_view_rect(self, L):
        x = self.page_x(L.page) + L.rect.x0 * self.zoom
        y = self.tops[L.page] + L.rect.y0 * self.zoom - self.sy
        return QRectF(x, y, L.rect.width * self.zoom, L.rect.height * self.zoom)

    def set_zoom(self, z):
        z = min(max(z, 0.1), 8.0)
        cy = self.sy + self.height() / 2
        i = self.page_at(cy)
        frac = (cy - self.tops[i]) / (self.sizes[i][1] * self.zoom)
        fx = (self.sx + self.width() / 2) / self.content_w
        self.zoom = z
        self.relayout()
        self.sy = self.tops[i] + frac * self.sizes[i][1] * z - self.height() / 2
        self.sx = fx * self.content_w - self.width() / 2
        self.clamp()
        self.update()

    def apply_fit(self):
        if self.fit == "w":
            self.set_zoom((self.width() - 2 * GAP) / max(w for w, _ in self.sizes))
        elif self.fit == "s":
            i = self.current_page()
            self.set_zoom((self.height() - 2 * GAP) / self.sizes[i][1])
            self.sy = self.tops[i] - (self.height() - self.sizes[i][1] * self.zoom) / 2
            self.clamp()
            self.update()
        elif self.fit == "p":
            self.show_slide(self.slide, push=False)

    def resizeEvent(self, e):
        self._bar.place()
        if hasattr(self, "tree_sitter"):
            self.tree_sitter.resize_to_parent()
        self.relayout()
        if self.fit:
            self.apply_fit()
        if self.sel_active:
            self.build_preview(self.links[self.sel])
        if self._leave_page is not None:
            self.goto_page(self._leave_page, push=False)

    # ----------------------------------------------------------- rendering
    def page_image(self, i):
        dpr = self.devicePixelRatioF()
        key = (i, round(self.zoom * dpr, 4))
        img = self.cache.get(key)
        if img is not None:
            self.cache.move_to_end(key)
            return img
        s = self.zoom * dpr
        pix = self.doc[i].get_pixmap(matrix=fitz.Matrix(s, s), alpha=False)
        img = QImage(
            pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888
        ).copy()
        img.setDevicePixelRatio(dpr)
        self.cache[key] = img
        total = sum(v.sizeInBytes() for v in self.cache.values())
        while len(self.cache) > 2 and total > CACHE_BYTES:
            _, old = self.cache.popitem(last=False)
            total -= old.sizeInBytes()
        return img

    def _invert_rect(self, p, r):
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
        p.fillRect(r, Qt.GlobalColor.white)
        p.restore()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0) if self.presenting else BG)
        vw, vh = self.width(), self.height()

        i = self.page_at(self.sy)
        while i < self.n and self.tops[i] - self.sy < vh:
            if self.presenting and i != self.slide:  # one slide at a time
                i += 1
                continue
            pw, ph = self.sizes[i][0] * self.zoom, self.sizes[i][1] * self.zoom
            x, y = self.page_x(i), self.tops[i] - self.sy
            if y + ph > 0 and x + pw > 0 and x < vw:
                r = QRectF(x, y, pw, ph)
                p.drawImage(r, self.page_image(i))
                if self.invert:
                    self._invert_rect(p, r)
                if self.search is not None:
                    self._draw_hits(p, i, x, y)
                if self._sync is not None and self._sync[0] == i:
                    self._draw_sync(p, x, y)
                if self.cursor is not None:
                    self._draw_cursor(p, i, x, y)
            i += 1

        link = self._links[self.sel] if 0 <= self.sel < len(self._links) else None
        if self.sel_active and link is not None:
            r = self.link_view_rect(link)
            p.fillRect(r, QColor(140, 100, 167, 90))
            p.setPen(QPen(ACCENT, 1.5))
            p.drawRect(r)

            if self.preview is not None and self.link_visible(self.sel):
                pix, w, h = self.preview
                x = min(max(r.left() - 16, 8), max(8, vw - w - 8))
                below, above = vh - r.bottom() - 12, r.top() - 12
                if h + 8 <= below:
                    y = r.bottom() + 8
                elif h + 8 <= above:
                    y = r.top() - 8 - h
                else:
                    y = min(r.bottom() + 8, vh - h - 8)
                y = max(y, 8)
                p.fillRect(QRectF(x - 3, y - 3, w + 6, h + 6), ACCENT)
                p.drawPixmap(QPointF(x, y), pix)
                if self.invert:
                    self._invert_rect(p, QRectF(x, y, w, h))

        if self.toc_open:
            self._draw_toc(p)

        # status line
        txt = f" {self.current_page() + 1}/{self.n}  {int(self.zoom * 100)}% "
        if self.num:
            txt += f" :{self.num} "
        if self.sel_active and link is not None:
            kind = f" {self.preview_kind}" if self.preview_kind else ""
            txt += f" link {self.sel + 1}/{len(self._links)} -> p.{link.dpage + 1}{kind} "
        if self.cursor is not None:
            mode = "CURSOR" if self.anchor is None else "VISUAL"
            txt += f" -- {mode}{' LINE' if self.anchor is not None and self.linewise else ''} -- "
        if self.flash:
            txt += f" {self.flash} "
        if self.presenting:  # zen: only a page number being typed is shown
            txt = f" :{self.num} " if self.num else ""
        if txt:
            p.setFont(QFont("monospace", 10))
            w = p.fontMetrics().horizontalAdvance(txt) + 8
            bar = QRectF(0, vh - 22, w, 22)
            p.fillRect(bar, QColor(0, 0, 0, 180))
            p.setPen(QColor(230, 230, 230))
            p.drawText(bar, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)

        if self.help:
            draw_help(p, QRectF(self.rect()))

    # ---------------------------------------------------------- navigation
    def scroll_by(self, dx, dy):
        self.sx += dx
        self.sy += dy
        self.clamp()
        self.update()

    def push_history(self):
        # while presenting, history is a list of slide numbers (the normal one is put aside)
        self.history.append(self.slide if self.presenting else (self.zoom, self.sx, self.sy))
        del self.history[:-100]

    def go_back(self):
        if self.presenting:
            if self.history:
                self.show_slide(self.history.pop(), push=False)
            return
        if not self.history:
            return
        z, sx, sy = self.history.pop()
        if abs(z - self.zoom) > 1e-6:
            self.fit = None
            self.zoom = z
            self.relayout()
        self.sx, self.sy = sx, sy
        self.close_preview()
        self.clamp()
        self.update()

    def close_preview(self):
        self.sel_active = False
        self.preview = None
        self.preview_kind = ""

    def goto_page(self, p, push=True):
        p = min(max(p, 0), self.n - 1)
        if self.presenting:
            self.show_slide(p, push=push)
            return
        if push:
            self.push_history()
        self.close_preview()
        self.sy = self.tops[p]
        self.clamp()
        self.update()

    def page_top(self):
        self.sy = self.tops[self.current_page()]
        self.clamp()
        self.update()

    def page_bottom(self):
        i = self.current_page()
        self.sy = self.tops[i] + self.sizes[i][1] * self.zoom - self.height()
        self.clamp()
        self.update()

    def _drop_number(self):
        """Forget a half-typed number (a page, or a contents entry while the panel is open)."""
        self.num = ""
        self.num_timer.stop()

    def feed_digit(self, d):
        # the same buffer serves both: pages normally, contents entries while the panel is open
        limit = len(self.toc_entries()) if self.toc_open else self.n
        buf = self.num + d
        if int(buf) > limit:  # can't be a valid number: flush old, start over
            self.commit_number()
            buf = d
        if int(buf) == 0:
            self._drop_number()
            self.update()
            return
        self.num = buf
        if int(buf) * 10 > limit:  # no longer digit could still be valid
            self.commit_number()
        else:
            self.num_timer.start(NUM_TIMEOUT_MS)
        self.update()

    def commit_number(self):
        self.num_timer.stop()
        if self.num:
            n = int(self.num)
            self.num = ""
            if self.toc_open:
                self._toc_select(n - 1)  # only highlights: Enter does the actual jump
            else:
                self.goto_page(n - 1)
        self.update()

    # --------------------------------------------------------------- links
    def link_visible(self, i):
        r = self.link_view_rect(self.links[i])
        return (
            r.bottom() > 0 and r.top() < self.height() and r.right() > 0 and r.left() < self.width()
        )

    def entry_link(self, d):
        """Pick the link to start cycling from when nothing sensible is selected."""
        lo, hi = self.sy, self.sy + self.height()
        if d > 0:
            for i, L in enumerate(self.links):
                if self.tops[L.page] + L.rect.y1 * self.zoom >= lo:
                    return i
            return 0
        for i in range(len(self.links) - 1, -1, -1):
            L = self.links[i]
            if self.tops[L.page] + L.rect.y0 * self.zoom <= hi:
                return i
        return len(self.links) - 1

    def cycle(self, d):
        if not self.links:
            return
        if self.presenting:  # only the links on the slide being shown
            here = [i for i, L in enumerate(self.links) if L.page == self.slide]
            if not here:
                return
            if self.sel in here:
                i = here[(here.index(self.sel) + d) % len(here)]
            else:
                i = here[0] if d > 0 else here[-1]
        elif self.sel >= 0 and self.link_visible(self.sel):
            i = (self.sel + d) % len(self.links)
        else:
            i = self.entry_link(d)
        self.sel = i
        self.sel_active = True
        L = self.links[i]
        self.build_preview(L)
        if not self.presenting:
            self.ensure_visible(L)
        self.update()

    def ensure_visible(self, L):
        vh, vw = self.height(), self.width()
        r = self.link_view_rect(L)
        if r.top() < 0.06 * vh or r.bottom() > 0.94 * vh:
            self.sy += r.top() - 0.3 * vh
            self.clamp()
            r = self.link_view_rect(L)
        if r.left() < 0 or r.right() > vw:
            self.sx += r.center().x() - vw / 2
            self.clamp()
            r = self.link_view_rect(L)
        if self.preview is not None:
            need = self.preview[2] + 14
            if need > vh - r.bottom() and need > r.top():
                self.sy += r.top() - 0.08 * vh
                self.clamp()

    def follow(self, i):
        L = self.links[i]
        self.push_history()
        self.close_preview()
        if self.presenting:
            self.show_slide(L.dpage, push=False)
            return
        h = self.sizes[L.dpage][1]
        y = min(max(L.dest.y, 0), h)
        self.sy = self.tops[L.dpage] + y * self.zoom - 0.2 * self.height()
        self.clamp()
        self.update()

    # ------------------------------------------------------ preview content
    def lines_of(self, pno):
        """[(Rect, text)] for every text line on a page (cached)."""
        if pno not in self._lines:
            out, flags = [], []
            for b in self.doc[pno].get_text("dict", flags=TEXT_FLAGS)["blocks"]:
                if b.get("type") != 0:
                    continue
                for ln in b["lines"]:
                    t = "".join(s["text"] for s in ln["spans"]).strip()
                    if t:
                        out.append((fitz.Rect(ln["bbox"]), t))
                        flags.append(
                            any(MATH_FONT_RE.search(s.get("font", "")) for s in ln["spans"])
                            or any(
                                c in MATH_CHARS
                                or "\u0370" <= c <= "\u03ff"
                                or "\uf000" <= c <= "\uf8ff"
                                for c in t
                            )
                        )
            self._lines[pno] = out
            self._mathflag[pno] = flags
        return self._lines[pno]

    def refs_start(self):
        """(page, y) of the last 'References' heading in the document, or None."""
        if not self._refs_done:
            self._refs_done = True
            for pno in range(self.n - 1, -1, -1):
                hits = [(r.y0, r.x0) for r, t in self.lines_of(pno) if REFS_RE.match(t)]
                if hits:
                    y, x = max(hits)
                    self._refs = (pno, y, x)
                    break
        return self._refs

    def in_refs(self, pno, x, y):
        """True if (x, y) on page pno lies after the 'References' heading (column-aware)."""
        refs = self.refs_start()
        if not refs:
            return False
        if pno != refs[0]:
            return pno > refs[0]
        c, cr = self.column(pno, x), self.column(pno, refs[2])
        if c == cr:
            return y >= refs[1] - 2
        return c[0] > cr[0]  # a later column on the same page

    def _page_layout(self, pno):
        """'two' / 'one' / None (too little text to tell).

        A two-column page has long lines on both sides of the gutter and (almost) none crossing it;
        a one-column page has body lines that all cross the middle.  Counting *short* fragments
        instead (as math-heavy one-column pages are full of them) gives false positives."""
        W = self.doc[pno].rect.width
        long_ = [r for r, _ in self.lines_of(pno) if r.width >= 0.25 * W]
        if len(long_) < 10:
            return None
        left = [r for r in long_ if r.x1 <= 0.55 * W]
        right = [r for r in long_ if r.x0 >= 0.45 * W]
        cross = len(long_) - len(left) - len(right)
        return "two" if len(left) >= 5 and len(right) >= 5 and cross < 0.3 * len(long_) else "one"

    def _doc_two_column(self):
        if not hasattr(self, "_two"):
            votes = [self._page_layout(p) for p in range(0, self.n, max(1, self.n // 12))]
            votes = [v for v in votes if v]
            self._two = votes.count("two") * 2 > len(votes)
        return self._two

    def columns(self, pno):
        """[(x0, x1), ...] text columns of a page (two for two-column papers), cached.

        Edges are percentiles over the *long* lines only, so a centred page number, a title or a
        short heading cannot drag a column edge across the gutter."""
        if pno not in self._cols:
            W = self.doc[pno].rect.width
            rs = [r for r, _ in self.lines_of(pno)]
            cols = [(0.0, W)]

            def edges(grp):
                long_ = [r for r in grp if r.width >= 0.2 * W] or grp
                xs0 = sorted(r.x0 for r in long_)
                xs1 = sorted(r.x1 for r in long_)
                return xs0[int(0.1 * (len(xs0) - 1))], xs1[int(round(0.9 * (len(xs1) - 1)))]

            if rs:
                layout = self._page_layout(pno) or ("two" if self._doc_two_column() else "one")
                cols = [edges(rs)]
                if layout == "two":
                    left = [r for r in rs if r.x1 <= 0.55 * W]
                    right = [r for r in rs if r.x0 >= 0.45 * W]
                    if left and right:
                        lcol, r_ = edges(left), edges(right)
                        if lcol[1] < r_[0]:
                            cols = [lcol, r_]
            self._cols[pno] = cols
        return self._cols[pno]

    def column(self, pno, x):
        """x-range of the text column containing x (handles two-column papers)."""
        cols = self.columns(pno)
        if len(cols) == 1:
            return cols[0]
        return cols[0] if x < (cols[0][1] + cols[1][0]) / 2 else cols[1]

    def near_line(self, pno, d, cx0, cx1):
        """First text line in the column whose centre lies below the anchor."""
        col = [(r, t) for r, t in self.lines_of(pno) if r.x0 >= cx0 - 4 and r.x1 <= cx1 + 4]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        for r, t in col:
            if (r.y0 + r.y1) / 2 > d.y + 1:
                return r, t
        return None, ""

    def classify(self, L, cx0, cx1):
        d, t = L.dest, L.text.lower()
        nk = name_kind(L.name)
        if nk:
            return nk
        if self.in_refs(L.dpage, d.x, d.y):
            return "cite"
        near_r, near_t = self.near_line(L.dpage, d, cx0, cx1)
        if near_r is not None and re.match(r"^\s*\[\d+\]", near_t):
            return "cite"
        if re.search(r"fig|table|tab\.|algorithm", t) or self.find_caption(L.dpage, d, 40):
            return "float"
        if re.search(r"\beqs?\b|equation|^\(\s*\d", t):
            return "eq"
        for r, tx in self.lines_of(L.dpage):
            if d.y - 6 <= r.y0 <= d.y + EQ_BELOW and r.x1 >= cx1 - 30 and EQNUM_RE.search(tx):
                return "eq"
        if re.fullmatch(r"\[[\d,\s\-–]+\]", t) or "et al" in t:
            return "cite"
        return "generic"

    def find_caption(self, pno, d, tol):
        best = None
        for r, t in self.lines_of(pno):
            if CAP_RE.match(t) and d.y - tol <= r.y0 <= d.y + max(tol, 520):
                if tol < 520 and abs(r.y0 - d.y) > tol:
                    continue
                if best is None or abs(r.y0 - d.y) < abs(best.y0 - d.y):
                    best = r
        return best

    @staticmethod
    def cite_label(L):
        """'[12]' / '[2,' / '3].' -> '12' / '2' / '3'; None for author-year links."""
        m = CITE_NUM_RE.match(L.text)
        return m.group(1) if m else None

    def cite_span(self, pno, d, cx0, cx1, label=None):
        col = [(r, t) for r, t in self.lines_of(pno) if r.x0 >= cx0 - 4 and r.x1 <= cx1 + 4]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        start = next((i for i, (r, _) in enumerate(col) if (r.y0 + r.y1) / 2 > d.y + 1), None)
        if label:
            # The anchor sits a little above its entry, but exactly where depends on the class file.
            # If the entry we landed on does not carry the number we followed, trust the number.
            lab = re.escape(label)
            pat = re.compile(rf"^\s*(?:\[{lab}\]|\({lab}\)|{lab}[.)]\s)")
            if start is None or not pat.match(col[start][1]):
                # never "correct" onto a numbered section heading: only accept entries in the reference list
                cand = [
                    i
                    for i, (r, t) in enumerate(col)
                    if pat.match(t)
                    and abs(r.y0 - d.y) < 160
                    and (self.in_refs(pno, r.x0, r.y0) or t.lstrip().startswith("["))
                ]
                if cand:
                    start = min(cand, key=lambda i: abs(col[i][0].y0 - d.y))
        if start is None:
            return d.y - 4, d.y + 70
        rows = []
        for r, t in col[start:]:
            if rows and abs(r.y0 - rows[-1]["y0"]) < 3:
                rows[-1]["r"] = _union(rows[-1]["r"], r)
                rows[-1]["t"] += " " + t
                rows[-1]["x0"] = min(rows[-1]["x0"], r.x0)
            else:
                rows.append({"y0": r.y0, "r": fitz.Rect(r), "t": t, "x0": r.x0})
            if len(rows) > 12:
                break
        first = rows[0]
        lh = max(first["r"].height, 6.0)
        hanging = len(rows) > 1 and rows[1]["x0"] > first["x0"] + 3
        end = first["r"].y1
        for i, row in enumerate(rows[1:], 1):
            if row["r"].y0 - end > 0.9 * lh:
                break
            if LABEL_RE.match(row["t"]):
                break
            if hanging and row["x0"] <= first["x0"] + 1.5:
                break
            end = row["r"].y1
            if i >= 7:
                break
        return first["r"].y0 - 3, end + 3

    def float_rect(self, pno, d):
        """Rect of the figure/table whose caption is near the anchor, or None."""
        page = self.doc[pno]
        P = page.rect
        cap = self.find_caption(pno, d, 40) or self.find_caption(pno, d, 520)
        if cap is None:
            return None
        lines = self.lines_of(pno)
        lh = max(cap.height, 6.0)
        region = fitz.Rect(cap)
        for r, _ in sorted(lines, key=lambda a: a[0].y0):
            if (
                r.y0 > region.y1 - 0.5
                and r.y0 - region.y1 < 0.6 * lh
                and min(r.x1, region.x1) - max(r.x0, region.x0) > 0.5 * min(r.width, region.width)
                and region.height < 12 * lh
            ):
                region = _union(region, r)
        cap_rect = fitz.Rect(region)

        gr = []
        with contextlib.suppress(Exception):
            gr += [fitz.Rect(im["bbox"]) for im in page.get_image_info()]
        with contextlib.suppress(Exception):
            draw = getattr(page, "get_cdrawings", page.get_drawings)  # the lighter variant
            gr += [fitz.Rect(dr["rect"]) for dr in draw()]
        gr = [g for g in gr if not (g.width > 0.95 * P.width and g.height > 0.8 * P.height)]

        def touches(g, reg):
            ox = min(g.x1, reg.x1) - max(g.x0, reg.x0)
            if ox < 0.2 * min(max(g.width, 1.0), reg.width):
                return False
            return max(g.y0 - reg.y1, reg.y0 - g.y1, 0) <= 40

        used, changed = set(), True
        while changed:
            changed = False
            for i, g in enumerate(gr):
                if i not in used and touches(g, region):
                    region = _union(region, g)
                    used.add(i)
                    changed = True

        if not used:  # nothing graphical found: guess by caption type
            first = next((t for r, t in lines if abs(r.y0 - cap.y0) < 0.5), "")
            if re.match(r"^\s*tab", first, re.I):
                region = fitz.Rect(cap_rect.x0, cap_rect.y0 - 6, cap_rect.x1, cap_rect.y1 + 160)
            else:
                region = fitz.Rect(cap_rect.x0, cap_rect.y0 - 260, cap_rect.x1, cap_rect.y1 + 6)

        region = fitz.Rect(region.x0 - 8, region.y0 - 10, region.x1 + 8, region.y1 + 6)
        if region.height > FLOAT_MAX_H:
            region.y0 = (
                region.y1 - FLOAT_MAX_H if cap.y0 > (region.y0 + region.y1) / 2 else region.y0
            )
            region.y1 = min(region.y1, region.y0 + FLOAT_MAX_H)
        region.intersect(P)
        return region

    @staticmethod
    def eq_label(L):
        """'(4)' / 'Eq. 4' / '2.1.' -> '4' / '4' / '2.1' (the number printed next to the equation)."""
        m = LINK_NUM_RE.search(L.text)
        return m.group(0) if m else None

    def eq_clip(self, L, cx0, cx1):
        """Rect of the displayed equation a link points at, or None if it cannot be found.

        Strategy: find the equation number "(N)" at the right margin that belongs to the link
        (matching the number in the link text if there is one, else the closest to the anchor),
        then grow the region up and down over neighbouring math rows until we hit a body-text
        line, a gap that is too large, or another equation's number.
        """
        lines = self.lines_of(L.dpage)
        if not lines:
            return None
        spans = [
            (cx0, cx1),
            (min(r.x0 for r, _ in lines), max(r.x1 for r, _ in lines)),
        ]  # column, then page
        for n, (x0, x1) in enumerate(spans):
            clip = self._eq_in_span(L, x0, x1, strict=bool(n))
            if clip is not None:
                return clip
        return None

    def _eq_in_span(self, L, x0, x1, strict=False):
        d, label = L.dest, self.eq_label(L)
        lines = self.lines_of(L.dpage)
        flags = self._mathflag[L.dpage]
        col = [
            (r, t, flags[i]) for i, (r, t) in enumerate(lines) if r.x0 >= x0 - 4 and r.x1 <= x1 + 4
        ]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        if not col:
            return None
        lh = statistics.median(r.height for r, _, _ in col)

        tags = []  # (rect, "3") for every equation number in the span
        for r, t, _ in col:
            ts = t.strip()
            if r.x1 < x1 - 40:  # equation numbers are flush right
                continue
            if TAG_RE.match(ts) or (
                EQNUM_RE.search(ts) and len(re.findall(r"[A-Za-z]{3,}", ts)) < 4
            ):
                m = TAG_NUM_RE.search(ts)
                tags.append((r, m.group(1) if m else ""))

        def dy(r):  # the anchor sits ~one baselineskip above the equation
            return abs((r.y0 + r.y1) / 2 - d.y - 12)

        if strict:  # whole-page pass (display spanning both columns)
            cand = [(r, n) for r, n in tags if label and n == label and dy(r) < 40]
        else:
            near = [(r, n) for r, n in tags if abs((r.y0 + r.y1) / 2 - d.y) < 250]
            cand = [(r, n) for r, n in near if label and n == label] or [
                (r, n) for r, n in near if -30 <= (r.y0 + r.y1) / 2 - d.y <= 150
            ]
        if not cand:
            return None
        tag = min(cand, key=lambda a: dy(a[0]))[0]

        rows = []  # [union rect, has_tag, text, has_math]
        for r, t, m in col:
            if rows and min(rows[-1][0].y1, r.y1) - max(rows[-1][0].y0, r.y0) > 0.3 * min(
                rows[-1][0].height, r.height
            ):
                rows[-1][0] = _union(rows[-1][0], r)
                rows[-1][2] += " " + t
                rows[-1][3] = rows[-1][3] or m
            else:
                rows.append([fitz.Rect(r), False, t, m])
        ti = None
        for i, row in enumerate(rows):
            for r, _ in tags:
                if row[0].y0 - 1 <= (r.y0 + r.y1) / 2 <= row[0].y1 + 1:
                    row[1] = True
            if row[0].y0 - 1 <= (tag.y0 + tag.y1) / 2 <= row[0].y1 + 1:
                ti = i
        if ti is None:
            return None

        def prose(row):
            """Running text rather than math.  TeX sets the line before a display flush with a
            much smaller gap when it is short, so spacing alone cannot be trusted."""
            if len(re.findall(r"[A-Za-z]{3,}", row[2])) >= 5:
                return True
            return not row[3] and row[0].x0 <= x0 + 2  # flush-left and no math font

        thr = 1.0 * lh
        lo = hi = ti
        while (
            lo > 0
            and rows[lo][0].y0 - rows[lo - 1][0].y1 <= thr
            and not rows[lo - 1][1]
            and not prose(rows[lo - 1])
        ):
            lo -= 1
        while (
            hi < len(rows) - 1
            and rows[hi + 1][0].y0 - rows[hi][0].y1 <= thr
            and not rows[hi + 1][1]
            and not prose(rows[hi + 1])
        ):
            hi += 1
        reg = rows[lo][0]
        for row in rows[lo + 1 : hi + 1]:
            reg = _union(reg, row[0])
        y0, y1 = max(reg.y0 - 3, tag.y0 - 150), min(reg.y1 + 3, tag.y1 + 150)
        if lo > 0:  # do not crop into the neighbouring text line
            y0 = max(y0, rows[lo - 1][0].y1 + 0.5)
        if hi < len(rows) - 1:
            y1 = min(y1, rows[hi + 1][0].y0 - 0.5)
        return fitz.Rect(min(x0, reg.x0) - 6, y0, max(x1, reg.x1) + 6, y1)

    def compute_clip(self, L):
        """-> (clip rect on the destination page, kind of destination); cached on the link."""
        if L.clip is None:  # links are rebuilt when the PDF reloads, so this never goes stale
            L.clip = self._compute_clip(L)
        return L.clip

    def _compute_clip(self, L):
        P = self.doc[L.dpage].rect
        d = L.dest
        cx0, cx1 = self.column(L.dpage, d.x)
        kind = self.classify(L, cx0, cx1)
        clip = None
        if kind == "cite":
            y0, y1 = self.cite_span(L.dpage, d, cx0, cx1, self.cite_label(L))
        elif kind == "eq":
            clip = self.eq_clip(L, cx0, cx1)
            y0, y1 = d.y - EQ_ABOVE, d.y + EQ_BELOW
        else:
            y0, y1 = d.y - GENERIC_ABOVE, d.y + GENERIC_BELOW
        if clip is None:
            clip = fitz.Rect(cx0 - 6, y0, cx1 + 6, y1)
        if kind == "float":
            fr = self.float_rect(L.dpage, d)
            if fr is not None and not fr.is_empty:
                clip = fr
        clip.intersect(P)
        if clip.is_empty or clip.height < 12 or clip.width < 12:
            clip = fitz.Rect(P.x0, max(d.y - 20, 0), P.x1, min(d.y + 150, P.y1))
        return clip, kind

    def build_preview(self, L):
        try:
            clip, self.preview_kind = self.compute_clip(L)
            dpr = self.devicePixelRatioF()
            s = max(self.zoom, PREVIEW_MIN_SCALE)
            s = min(s, self.width() * 0.92 / clip.width, self.height() * 0.65 / clip.height)
            s = max(s, 0.4)
            pix = self.doc[L.dpage].get_pixmap(
                matrix=fitz.Matrix(s * dpr, s * dpr), clip=clip, alpha=False
            )
            img = QImage(
                pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888
            ).copy()
            qp = QPixmap.fromImage(img)
            qp.setDevicePixelRatio(dpr)
            self.preview = (qp, pix.width / dpr, pix.height / dpr)
        except Exception as ex:  # never crash the viewer over a preview
            print(f"preview failed: {ex!r}", file=sys.stderr)
            self.preview = None

    # -------------------------------------------------------------- input
    def wheelEvent(self, e):
        if self.help:
            return
        d = e.angleDelta()
        if self.presenting:  # a wheel notch flips one slide; zooming is locked
            if not e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._wheel += d.y()
                if abs(self._wheel) >= 120:
                    self.show_slide(self.slide + (1 if self._wheel < 0 else -1), push=False)
                    self._wheel = 0.0
            return
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.fit = None
            self.set_zoom(self.zoom * (ZOOM_STEP if d.y() > 0 else 1 / ZOOM_STEP))
        else:
            self.scroll_by(-d.x() * 0.6, -d.y() * 0.6)

    def keyPressEvent(self, e):
        self._key(e)
        if self.cursor is not None:  # the key may have moved the view away from the cursor
            self._cursor_follow_view()
            self.update()

    def _key(self, e):
        k, m, t = e.key(), e.modifiers(), e.text()
        K = Qt.Key
        ctrl = bool(m & Qt.KeyboardModifier.ControlModifier)
        shift = bool(m & Qt.KeyboardModifier.ShiftModifier)
        vh = self.height()

        if self.help and (k == K.Key_Escape or t == "`" or k == K.Key_QuoteLeft):
            self._toggle_help()
            return

        if self.toc_open and self._toc_key(k, m, t):
            return

        if ctrl and k == K.Key_Backslash:
            if not self.presenting:  # the PDF hotbar is not available while presenting
                self.tree_sitter.toggle()
            return

        if ctrl:
            if k == K.Key_D:
                self.scroll_by(0, vh / 2)
            elif k == K.Key_U:
                self.scroll_by(0, -vh / 2)
            elif k == K.Key_O:
                self.go_back()
            elif k == K.Key_Q:
                self.close()
            return

        line_start = t == "0" and self.cursor is not None and not self.num  # 0 in the cursor
        if len(t) == 1 and t in "0123456789" and not line_start:
            self.feed_digit(t)
            return
        if self.num and k not in (K.Key_Escape, K.Key_Return, K.Key_Enter):
            self.commit_number()

        if self.presenting and self._presentation_key(k, t, shift):
            return
        if self._cursor_key(k, t):
            return

        if k in (K.Key_Return, K.Key_Enter):
            if self.num:
                self.commit_number()
            elif self.sel_active:
                self.follow(self.sel)
        elif k == K.Key_Escape:
            if self.num:
                self.num = ""
                self.num_timer.stop()
            elif self.sel_active or self.search is None:
                self.close_preview()
            else:
                self.close_search()
            self.update()
        elif k == K.Key_Backspace:
            self.go_back()
        elif k in (K.Key_Space, K.Key_PageDown):
            self.scroll_by(0, vh * 0.9)
        elif k == K.Key_PageUp:
            self.scroll_by(0, -vh * 0.9)
        elif k == K.Key_Tab:
            self.cycle(1)
        elif k == K.Key_Backtab:
            self.cycle(-1)
        elif t == "?" or k == K.Key_Question:
            self.cycle(-1)
        elif t == "/" or k == K.Key_Slash:
            self.cycle(-1 if shift else 1)
        elif t == "c":
            self.toggle_toc()
        elif t == "f":
            self._bar.open()
        elif t == "`" or k == K.Key_QuoteLeft:
            self._toggle_help()
        elif t == "n":
            self.search_step(True)
        elif t == "N":
            self.search_step(False)
        elif t == "j":
            self.scroll_by(0, STEP)
        elif t == "k":
            self.scroll_by(0, -STEP)
        elif t == "h":
            self.scroll_by(-STEP, 0)
        elif t == "l":
            self.scroll_by(STEP, 0)
        elif t == "w":
            self.fit = "w"
            self.apply_fit()
        elif t == "s":
            self.fit = "s"
            self.apply_fit()
        elif t == "t":
            self.page_top()
        elif t == "b":
            self.page_bottom()
        elif t == "T":
            self.goto_page(0)
        elif t == "B":
            self.goto_page(self.n - 1)
            self.page_bottom()
        elif t == "J":
            self.goto_page(self.current_page() + 1, push=False)
        elif t == "K":
            self.goto_page(self.current_page() - 1, push=False)
        elif t in ("+", "="):
            self.fit = None
            self.set_zoom(self.zoom * ZOOM_STEP)
        elif t == "-":
            self.fit = None
            self.set_zoom(self.zoom / ZOOM_STEP)
        elif t == "i":
            self.invert = not self.invert
            self.update()
        elif t == "p":
            self.toggle_presentation()
        elif t == "v":
            self.enter_cursor()
        elif t == "V":
            self.enter_cursor(linewise=True)
        elif t == "E":
            self.inverse_search()
        elif t == "q":
            self.close()


def run(path, forward=None):
    """Open the viewer on path (the command line is read by kpdf.main); forward is a
    --synctex-forward request to carry out once the window is up."""
    app = QApplication(sys.argv[:1])
    try:
        v = Viewer(path)
    except Exception as ex:
        sys.exit(f"kpdf: cannot open {path}: {ex}")
    v.show()
    if forward is not None:
        QTimer.singleShot(0, lambda: v.forward_search(forward))
    sys.exit(app.exec())
