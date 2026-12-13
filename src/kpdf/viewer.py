"""The viewer window: layout, rendering and keys.  helptext.py lists the keys."""

import bisect
import os
import sys
from collections import OrderedDict
from functools import cache

import pymupdf as fitz
from PyQt6.QtCore import (
    QFileSystemWatcher,
    QLoggingCategory,
    QPointF,
    QProcess,
    QRectF,
    QSocketNotifier,
    Qt,
    QTimer,
    QUrl,
)
from PyQt6.QtGui import (
    QClipboard,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import QApplication, QWidget

from . import state, synctex
from .cursor import PageText
from .helpview import draw_help
from .helpview import layout as help_layout
from .links import finite, hint_labels, iter_page_links, named_point
from .preview import ENTRY_LABEL_RE, Previews
from .search import PageSearch
from .searchbar import SearchBar
from .tree_sitter import PdfTreeSitter

GAP = 12  # px between pages
STEP = 70  # px per h/j/k/l press
ZOOM_STEP = 1.1
NUM_TIMEOUT_MS = 450  # wait this long for another digit of a page number
PREVIEW_MIN_SCALE = 1.3  # previews are rendered at least this readable
PREFETCH_MS = 40  # after / or ?, wait this long (the screen is painted) and ready the next preview
CACHE_BYTES = 512 * 1024 * 1024  # rendered pages kept
BG = QColor(38, 38, 38)
STATUS_BG, STATUS_FG = QColor(0, 0, 0, 180), QColor(230, 230, 230)
ACCENT = QColor(140, 100, 167)
LINK_FILL = QColor(140, 100, 167, 90)  # the selected link
HIT = QColor(255, 220, 0, 95)  # search match
HIT_CUR = QColor(255, 140, 0, 150)  # the match n / N is on
CURSOR_FILL = QColor(140, 100, 167, 60)
SELECTION = QColor(140, 100, 167, 85)
SYNC = QColor(140, 100, 167, 70)  # what a SyncTeX forward search points at
HINT_LINK = QColor(140, 100, 167, 55)  # a link that has a hint label (F)
HINT_FG = QColor(255, 255, 255)
FLASH_MS = 1800  # status messages ("yanked 12 words")
SYNC_MS = 2500

# dark mode (i): each page's lightness is inverted with its hues kept (red stays red), then a grey
# veil painted over it softens pure black / white to DARK_BG / DARK_FG
DARK_BG, DARK_FG = 28, 220
_veil = 1 - (DARK_FG - DARK_BG) / 255
DARK_VEIL = QColor(*[round(DARK_BG / _veil)] * 3, round(255 * _veil))

TOC_FRAC, TOC_MIN_W, TOC_MAX_W = 0.3, 240, 520  # contents panel width: share of the window, clamped
TOC_BG = QColor(22, 22, 22, 245)
TOC_SEL = QColor(140, 100, 167, 120)
TOC_FG = QColor(220, 220, 240)
TOC_DIM = QColor(130, 130, 150)

# live reload: a compile rewrites the PDF in a burst of file events
RELOAD_DEBOUNCE_MS = 150
RELOAD_RETRY_MS = 250  # while the file is still being written
RELOAD_MAX_TRIES = 60  # ~15 s, then wait for the next file event

# the cursor's words spell ligatures out, so a yanked "ﬁ" pastes as "fi"
WORD_FLAGS = fitz.TEXTFLAGS_WORDS & ~fitz.TEXT_PRESERVE_LIGATURES


@cache
def mono(size, italic=False, bold=False):
    """(font, metrics) of the monospace font at a point size, made once."""
    font = QFont("monospace", size)
    font.setItalic(italic)
    font.setBold(bold)
    return font, QFontMetrics(font)


def elide(s, n=72):
    """s cut down to n characters by taking out its middle, for the status line."""
    return s if len(s) <= n else s[: n * 2 // 3] + "..." + s[-(n - 3 - n * 2 // 3) :]


def file_sig(path):
    """(mtime_ns, size), or None while the file is missing (latexmk replaces it)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def read_pdf(path, require_eof=False):
    """Open a private in-memory copy: MuPDF reads lazily, so a PDF opened by path renders garbage
    once a compile rewrites it.  require_eof rejects a file that is still being written, which MuPDF
    would otherwise 'repair' into one with pages missing."""
    with open(path, "rb") as f:
        data = f.read()
    if require_eof and b"%%EOF" not in data[-2048:]:
        raise ValueError("PDF is still being written")
    return fitz.open(stream=data, filetype="pdf")


class Viewer(QWidget):
    presenting = False  # presentation mode (p)
    slide = 0  # the slide shown while presenting
    _wheel = 0.0  # wheel delta collected towards one slide flip
    _leave_page = None  # page to put back at the top once the window has its size back

    def __init__(self, path):
        super().__init__()
        self.path = path
        self._sig = file_sig(path)  # before reading: a change during the read is then caught
        doc = read_pdf(path)
        if doc.needs_pass:
            raise SystemExit("Encrypted PDFs are not supported.")
        if doc.page_count == 0:
            raise SystemExit("Empty document.")

        self.zoom = 1.0
        self.sx = self.sy = 0.0
        self.fit = "w"  # "w" / "s" (fit width / height), "p" (presenting) or None (zoomed)
        self.invert = state.dark()  # dark mode (i), as it was last left
        self.cache = OrderedDict()  # (page, scale, dark) -> rendered QImage
        self.sel = -1  # selected link
        self.sel_active = False
        self.web_sel = None  # the web link picked with F: Enter opens it in the browser
        self.preview = None  # (QImage, logical w, logical h)
        self.preview_kind = ""
        self._pv_cache = OrderedDict()  # (link, zoom, window, dpr, dark) -> (image, w, h, kind)
        self._step = 1  # direction of the last / or ?
        self.hints = None  # [(label, Link, index | None for a web link)] while F shows them
        self.hint_typed = ""  # the start of a label typed so far
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.timeout.connect(self._prefetch)
        self.history = []  # places to go back to (Backspace / Ctrl-o)
        self.future = []  # places gone back from (Ctrl-i)
        self.num = ""  # digits typed so far
        self.num_timer = QTimer(self)
        self.num_timer.setSingleShot(True)
        self.num_timer.timeout.connect(self.commit_number)

        self.search = None  # PageSearch while searching
        self.s_cur = None  # (page, index) of the current match
        self._s_wrapped = False
        self._bar = None  # the search box, made on the first f
        self.help = False
        self.toc_open = False
        self.toc_sel = self.toc_top = 0  # selected entry, first entry on screen
        QTimer.singleShot(0, self._warm_help)

        self.cursor = None  # (page, word) of the word cursor (v)
        self.anchor = None  # the other end of the selection
        self.linewise = False  # V
        self._want = 0.0  # x that j / k keep to, from the column's left edge (vim's curswant)
        self._pending = ""  # i / a typed while selecting
        self.flash = ""
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._end_flash)
        self._sync = None  # (page, [boxes]) of a forward search while it is highlighted
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._end_sync)
        self._ipc = None  # (socket, path, notifier) that forward searches arrive on

        self._use_doc(doc)
        self.tree_sitter = PdfTreeSitter(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setWindowTitle(f"kpdf - {os.path.basename(path)}")
        self.resize(900, 1000)
        self.relayout()
        self.apply_fit()
        self._restore_position()
        self._init_watch()
        self._listen()

    def _use_doc(self, doc):
        """Show doc, keeping nothing of the previous document: rendered pages, links, previews,
        contents and the cursor's words all start over."""
        self.doc = doc
        self.n = doc.page_count
        self.sizes = [(r.width, r.height) for r in (page.rect for page in doc)]
        self.max_w = max(w for w, _ in self.sizes)
        self.cache.clear()
        self._cache_bytes = 0
        self._photos = {}  # page -> boxes of its raster images, which dark mode leaves alone
        self.previews = Previews(doc)
        self._links = []  # grows page by page, see _scan_page
        self._web = []  # the web links: F labels them, / and ? leave them out
        self._link_iter = iter_page_links(doc)
        self._scanned = 0  # pages whose links are in self._links
        QTimer.singleShot(0, self._pump_links)
        self.sel = -1
        self.hints = None
        self.close_preview()
        self._pv_cache.clear()
        self._toc = None
        self.page_text = PageText(doc, WORD_FLAGS)

    def open_pdf(self, path):
        """Show another PDF in this window (the hotbar)."""
        path = os.path.abspath(os.path.expanduser(path))
        if path == os.path.abspath(self.path):
            return
        sig = file_sig(path)
        doc = read_pdf(path)
        problem = "encrypted PDFs are not supported" if doc.needs_pass else ""
        problem = problem or ("empty document" if doc.page_count == 0 else "")
        if problem:
            doc.close()
            print(f"kpdf: {problem}", file=sys.stderr)
            return

        self._save_position()
        old = self.doc
        self.path, self._sig = path, sig
        self.zoom, self.sx, self.sy, self.fit = 1.0, 0.0, 0.0, "w"  # dark mode carries over
        self._use_doc(doc)
        self.toc_open = False
        self.history.clear()
        self.future.clear()
        self._drop_number()
        self.close_search()
        self.leave_cursor()
        self.help = False
        self._sync = None
        self.setWindowTitle(f"kpdf - {os.path.basename(path)}")
        self.relayout()
        self.apply_fit()
        self._restore_position()
        old.close()
        self._watch_path()
        self._listen()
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

    def reload_document(self, doc):
        """Swap in a fresh compile of the same PDF, keeping the view and the cursor where they were."""
        if doc.needs_pass or doc.page_count == 0:
            doc.close()
            return
        anchor, frac = self._anchor()
        at = None
        if self.cursor is not None:
            x0, y0, x1, y1, _ = self.page_text.word(self.cursor)
            at = (self.cursor[0], (x0 + x1) / 2, (y0 + y1) / 2)

        old, old_sizes = self.doc, self.sizes
        self._use_doc(doc)
        if at is not None:  # back on the nearest word of the new copy
            pno = min(at[0], self.n - 1)
            k = self.page_text.word_at(pno, at[1], at[2])
            self.anchor = None
            if k is None:
                self.leave_cursor()
            else:
                self._place_cursor((pno, k))

        if self.presenting:
            self.slide = min(self.slide, self.n - 1)
            self.show_slide(self.slide, push=False)
        else:
            self.relayout()
            self._centre_on(min(anchor, self.n - 1), frac)
            if self.fit in ("w", "s") and self.sizes != old_sizes:
                self.apply_fit()  # the page size changed: refit, else keep the zoom

        if self.search is not None:  # the old search holds the old document
            self.search = PageSearch(self.doc, self.search.needle)
            self.s_cur = None
            self._s_wrapped = False
            QTimer.singleShot(0, lambda s=self.search: self._pump_search(s))
        old.close()
        self.update()

    # ---- resume position (see state.py): three numbers per PDF, saved on close
    def _restore_position(self):
        pos = state.load(self.path)
        if pos is None:  # a new PDF starts at the top
            self.sy = 0.0
            self.clamp()
            return
        if pos.fit in ("w", "s"):
            self.fit = pos.fit
            self.apply_fit()
        else:
            self.fit = None
            self.set_zoom(float(pos.fit))
        self._centre_on(min(pos.page, self.n - 1), pos.frac)
        self.update()

    def _save_position(self):
        i, frac = self._anchor()
        fit = self.fit or f"{self.zoom:.3f}"
        state.save(self.path, state.Position(i, min(max(frac, 0.0), 1.0), fit))

    def closeEvent(self, e):
        if self.presenting:
            self._leave_presentation(restore_window=False)  # so the saved position is a normal one
        self._save_position()
        self._unlisten()
        super().closeEvent(e)

    # ---- help screen (helptext.py says what is on it, helpview.py draws it)
    def _warm_help(self):
        help_layout(self.width(), self.height())

    def _toggle_help(self):
        self.help = not self.help
        if self.help:
            if self._bar is not None:
                self._bar.hide()  # it would sit on top of the dimmed screen
        elif self.search is not None:
            self.bar.show()
        self.update()

    # ---- table of contents (c): a panel on the left, the PDF's own outline
    @staticmethod
    def _toc_point(dest):
        """(x, y) an outline entry points at, in raw PDF space (y up, see named_point), or None."""
        to = dest.get("to") if isinstance(dest, dict) else None
        if to is not None and finite(to[0], to[1]):
            return (float(to[0]), float(to[1]))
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
        font, fm = mono(10)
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
            y = named_point(self.doc[pno].transformation_matrix, {"to": pt}).y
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
            num_font, num_fm = mono(10, italic=True)  # entry numbers: never taken for page numbers
            nw = num_fm.horizontalAdvance("0" * len(str(len(entries))))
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
        if self.tree_sitter.isVisible():  # no hotbar while presenting
            self.tree_sitter.hide()
            self.setFocus()
        self.leave_cursor()  # a slide never scrolls: no cursor
        self._pres_saved = (self.fit, self.zoom, self.history, self.future, self.isMaximized())
        self.history, self.future = [], []  # while presenting, both hold slide numbers
        self.close_preview()
        self.slide = self.current_page()
        self.presenting = True
        self.fit = "p"
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.showFullScreen()
        self.show_slide(self.slide, push=False)  # the resize that follows refits to the real size

    def _leave_presentation(self, restore_window=True):
        fit, zoom, self.history, self.future, was_maximized = self._pres_saved
        page = self.slide
        self.presenting = False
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
    @property
    def bar(self):
        """The search box, made on first use: building it is half of the window's startup."""
        if self._bar is None:
            self._bar = SearchBar(self)
            self._bar.submitted.connect(self._submit_search)
            self._bar.cancelled.connect(self.close_search)
        return self._bar

    def close_search(self):
        self.search = None
        self.s_cur = None
        if self._bar is not None:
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
                self.bar.set_info("no matches", ok=False)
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
        return self.view_rect(page, r.x0, r.y0, r.x1, r.y1)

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
            self.bar.set_info("no matches", ok=False)
        else:
            self._show_hit(*hit)

    def _show_hit(self, page, idx, wrapped=False):
        if self.presenting:
            self.show_slide(page, push=False)
        self._show_box(self._hit_view_rect(page, idx))
        self.s_cur = (page, idx)
        self._s_wrapped = wrapped
        if self.cursor is not None:  # with the cursor shown, n / N carry it to the match
            self._place_cursor(self._word_at_hit(page, idx))
        self.close_preview()
        self.update()
        self._update_search_info()

    def _update_search_info(self):
        s = self.search
        if s is None:
            return
        if s.done and s.total == 0:
            self.bar.set_info("no matches", ok=False)
            return
        total = f"{s.total}" if s.done else f"{s.total}+"
        n = s.ordinal(*self.s_cur) if self.s_cur is not None else None
        text = f"{n}/{total}" if n else total
        self.bar.set_info(text + (" wrapped" if self._s_wrapped else ""))

    def _draw_hits(self, p, i):
        for k, r in enumerate(self.search.rects(i)):
            box = self.view_rect(i, r.x0, r.y0, r.x1, r.y1)
            if self.s_cur == (i, k):
                p.fillRect(box, HIT_CUR)
                p.setPen(QPen(ACCENT, 1.5))
                p.drawRect(box)
            else:
                p.fillRect(box, HIT)

    # ---- word cursor (v): a vim-style cursor on the text; v / V select from it, y yanks
    def _word_view_rect(self, pno, w):
        return self.view_rect(pno, *w[:4])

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
        """y: the link being previewed if there is one (as Esc closes it first), else the cursor's
        selection or word."""
        if self.sel_active or self.web_sel is not None:
            self._yank_link()
        elif self.cursor is not None:
            self._yank_words()

    @staticmethod
    def _copy(text):
        cb = QApplication.clipboard()
        cb.setText(text)
        if cb.supportsSelection():  # X11 / Wayland primary selection: middle-click pastes it too
            cb.setText(text, QClipboard.Mode.Selection)

    def _yank_link(self):
        """Copy the reference a citation points at (without its [12]), or a web link's address."""
        if self.web_sel is not None:
            self._copy(self.web_sel.uri.removeprefix("mailto:"))
            self.say("yanked the address")
            return
        L = self._links[self.sel]
        clip, kind = self.previews.clip(L)
        text = self.page_text.text_in(L.dpage, clip) if kind == "cite" else ""
        text = ENTRY_LABEL_RE.sub("", text, count=1)
        if not text:
            self.say("nothing to yank: no reference here")
            return
        self._copy(text)
        self.say(f"yanked {elide(text, 40)}")

    def _yank_words(self):
        """Copy the selection (or the word under the cursor); as in vim, the selection ends and the
        cursor goes to its start."""
        sel = self.selection()
        lo, hi = sel or (self.cursor, self.cursor)
        lines = sel is not None and self.linewise
        text = self.page_text.text(lo, hi, linewise=lines)
        self._copy(text)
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
        elif k == K.Key_Escape and not (self.sel_active or self.web_sel or self.num):
            if self.anchor is not None:
                self.anchor = None  # first Esc ends the selection, the next hides the cursor
            else:
                self.leave_cursor()
        else:
            return False
        self.update()
        return True

    def _draw_cursor(self, p, i):
        def box(r):
            return self.view_rect(i, *r[:4])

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
            r = self.view_rect(page, *first)
            if not self._comfortable(r):
                self.push_history()  # Backspace comes back
                self.close_preview()
            self._show_box(r)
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

    def _draw_sync(self, p):
        pno, boxes = self._sync
        for b in boxes:
            p.fillRect(self.view_rect(pno, *b).adjusted(-2, -1, 2, 1), SYNC)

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

    # ---- links are scanned a page at a time in idle time; / and ? scan ahead only as they need
    def _scan_page(self):
        """Add the next page's links.  False once every page is done."""
        if self._link_iter is None:
            return False
        try:
            found = next(self._link_iter)
        except StopIteration:
            self._link_iter = None
            return False
        self._links.extend(L for L in found if not L.uri)
        self._web.extend(L for L in found if L.uri)
        self._scanned += 1
        return True

    def _pump_links(self):
        """Idle work after opening, a page per call: the links, then the References heading."""
        if self._scan_page() or self.previews.refs_step():
            QTimer.singleShot(0, self._pump_links)

    def _scan_through(self, page):
        while self._scanned <= page and self._scan_page():
            pass

    def _links_from(self, i):
        """(index, link) from link i on, scanning further pages when they are needed."""
        while i < len(self._links) or self._scan_page():
            if i < len(self._links):
                yield i, self._links[i]
                i += 1

    @property
    def links(self):
        """Every link: scans the rest of the document."""
        while self._scan_page():
            pass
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
        self.content_w = max(self.max_w * self.zoom + 2 * GAP, self.width())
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

    def view_rect(self, pno, x0, y0, x1, y1):
        """A box on page pno, in PDF points, in window pixels."""
        z = self.zoom
        x, y = self.page_x(pno), self.tops[pno] - self.sy
        return QRectF(x + x0 * z, y + y0 * z, (x1 - x0) * z, (y1 - y0) * z)

    def link_view_rect(self, L):
        r = L.rect
        return self.view_rect(L.page, r.x0, r.y0, r.x1, r.y1)

    def _comfortable(self, r):
        """Is the window rect r well inside the window, not near its top or bottom edge?"""
        return r.top() >= 0.15 * self.height() and r.bottom() <= 0.85 * self.height()

    def _show_box(self, r):
        """Centre the window rect r: vertically unless it is comfortably in view, sideways if it is
        cut off."""
        if not self._comfortable(r):
            self.sy += r.center().y() - self.height() / 2
        if r.left() < 0 or r.right() > self.width():
            self.sx += r.center().x() - self.width() / 2
        self.clamp()

    def _anchor(self):
        """(page, fraction down it) at the middle of the window, the point that zooming, reloads
        and the saved position keep still."""
        cy = self.sy + self.height() / 2
        i = self.page_at(cy)
        return i, (cy - self.tops[i]) / (self.sizes[i][1] * self.zoom)

    def _centre_on(self, i, frac):
        self.sy = self.tops[i] + frac * self.sizes[i][1] * self.zoom - self.height() / 2
        self.clamp()

    def set_zoom(self, z):
        i, frac = self._anchor()
        fx = (self.sx + self.width() / 2) / self.content_w
        self.zoom = min(max(z, 0.1), 8.0)
        self.relayout()
        self.sx = fx * self.content_w - self.width() / 2
        self._centre_on(i, frac)
        self.update()

    def apply_fit(self):
        if self.fit == "w":
            self.set_zoom((self.width() - 2 * GAP) / self.max_w)
        elif self.fit == "s":
            i = self.current_page()
            self.set_zoom((self.height() - 2 * GAP) / self.sizes[i][1])
            self.sy = self.tops[i] - (self.height() - self.sizes[i][1] * self.zoom) / 2
            self.clamp()
            self.update()
        elif self.fit == "p":
            self.show_slide(self.slide, push=False)

    def resizeEvent(self, e):
        at_top = self.sy <= 0  # refitting keeps the window centre still: the top would slip away
        if self._bar is not None:
            self._bar.place()
        self.tree_sitter.resize_to_parent()
        self.relayout()
        if self.fit:
            self.apply_fit()
        if at_top and not self.presenting:
            self.sy = 0.0
            self.clamp()
        if self.sel_active:
            self.build_preview(self.sel)
        if self._leave_page is not None:
            self.goto_page(self._leave_page, push=False)

    # ----------------------------------------------------------- rendering
    def render(self, pno, scale, clip=None):
        """A page (or the clip of it) as a QImage, at scale times its size in pt; in dark mode
        with its lightness inverted."""
        dpr = self.devicePixelRatioF()
        m = fitz.Matrix(scale * dpr, scale * dpr)
        pix = self.doc[pno].get_pixmap(matrix=m, clip=clip, alpha=False)
        if self.invert:
            self._darken(pno, pix, m)
        fmt = QImage.Format.Format_RGB888
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, fmt).copy()
        img.setDevicePixelRatio(dpr)
        return img

    def photos(self, pno):
        """Boxes of a page's raster images, read once.  A page-sized one is left out: that is a
        scanned page, to be darkened like any other."""
        if pno not in self._photos:
            try:
                boxes = [fitz.Rect(im["bbox"]) for im in self.doc[pno].get_image_info()]
            except Exception:  # a damaged page must not take the viewer down
                boxes = []
            w, h = self.sizes[pno]
            self._photos[pno] = [
                b
                for b in boxes
                if finite(*b) and not b.is_empty and b.width * b.height < 0.5 * w * h
            ]
        return self._photos[pno]

    def _darken(self, pno, pix, m):
        """Invert pix's lightness and keep its hues, then put the photos back as they were: a photo
        with its lightness inverted looks wrong, a plot or a diagram does not (and those are mostly
        vector drawings anyway).  MuPDF does it in C, ~6 ms for a page at 150% (~25 ms on a HiDPI
        screen), once: the page cache keeps the result."""
        boxes = [ir for b in self.photos(pno) if not (ir := (b * m).irect & pix.irect).is_empty]
        orig = fitz.Pixmap(pix, 0) if boxes else None  # 0: no alpha, as pix
        fitz.mupdf.fz_invert_pixmap_luminance(pix.this)
        for ir in boxes:
            pix.copy(orig, ir)

    def page_image(self, i):
        key = (i, round(self.zoom * self.devicePixelRatioF(), 4), self.invert)
        img = self.cache.get(key)
        if img is not None:
            self.cache.move_to_end(key)
            return img
        img = self.cache[key] = self.render(i, self.zoom)
        self._cache_bytes += img.sizeInBytes()
        while len(self.cache) > 2 and self._cache_bytes > CACHE_BYTES:
            self._cache_bytes -= self.cache.popitem(last=False)[1].sizeInBytes()
        return img

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.GlobalColor.black if self.presenting else BG)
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
                    p.fillRect(r, DARK_VEIL)
                if self.search is not None:
                    self._draw_hits(p, i)
                if self._sync is not None and self._sync[0] == i:
                    self._draw_sync(p)
                if self.cursor is not None:
                    self._draw_cursor(p, i)
            i += 1

        link = self._links[self.sel] if 0 <= self.sel < len(self._links) else None
        chosen = link if self.sel_active else self.web_sel
        if chosen is not None:
            r = self.link_view_rect(chosen)
            p.fillRect(r, LINK_FILL)
            p.setPen(QPen(ACCENT, 1.5))
            p.drawRect(r)

            if self.sel_active and self.preview is not None and self.link_visible(self.sel):
                img, w, h = self.preview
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
                p.drawImage(QPointF(x, y), img)
                if self.invert:
                    p.fillRect(QRectF(x, y, w, h), DARK_VEIL)

        if self.hints is not None:
            self._draw_hints(p)

        if self.toc_open:
            self._draw_toc(p)

        # status line
        txt = f" {self.current_page() + 1}/{self.n}  {int(self.zoom * 100)}% "
        if self.num:
            txt += f" :{self.num} "
        if self.sel_active and link is not None:
            kind = f" {self.preview_kind}" if self.preview_kind else ""
            more = "+" if self._link_iter is not None else ""  # still being scanned
            txt += f" link {self.sel + 1}/{len(self._links)}{more} -> p.{link.dpage + 1}{kind} "
        elif self.web_sel is not None:
            txt += f" link -> {elide(self.web_sel.uri)} "
        if self.hints is not None:
            txt += f" -- HINT {self.hint_typed} -- " if self.hint_typed else " -- HINT -- "
        if self.cursor is not None:
            mode = "CURSOR" if self.anchor is None else "VISUAL"
            txt += f" -- {mode}{' LINE' if self.anchor is not None and self.linewise else ''} -- "
        if self.flash:
            txt += f" {self.flash} "
        if self.presenting:  # zen: only a page number being typed is shown
            txt = f" :{self.num} " if self.num else ""
        if txt:
            font, fm = mono(10)
            p.setFont(font)
            bar = QRectF(0, vh - 22, fm.horizontalAdvance(txt) + 8, 22)
            p.fillRect(bar, STATUS_BG)
            p.setPen(STATUS_FG)
            p.drawText(bar, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)

        if self.help:
            draw_help(p, QRectF(self.rect()))

    # ---------------------------------------------------------- navigation
    def scroll_by(self, dx, dy):
        self.sx += dx
        self.sy += dy
        self.clamp()
        self.update()

    def _here(self):
        # while presenting, history and future hold slide numbers (the normal ones are put aside)
        return self.slide if self.presenting else (self.zoom, self.sx, self.sy)

    def push_history(self):
        self.history.append(self._here())
        del self.history[:-100]
        self.future.clear()  # a new jump starts a new trail, as in vim

    def go_back(self):
        self._jump(self.history, self.future)

    def go_forward(self):
        self._jump(self.future, self.history)

    def _jump(self, src, dst):
        """Go to the last place in src, leaving a way back here in dst: Backspace / Ctrl-o walk
        from history into future, Ctrl-i walks back again."""
        if not src:
            return
        dst.append(self._here())
        if self.presenting:
            self.show_slide(src.pop(), push=False)
            return
        z, sx, sy = src.pop()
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
        self.web_sel = None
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
        return self._shown(self._links[i])

    def _shown(self, L):
        """Is any of link L in the window?"""
        r = self.link_view_rect(L)
        return (
            r.bottom() > 0 and r.top() < self.height() and r.right() > 0 and r.left() < self.width()
        )

    def entry_link(self, d):
        """Where cycling starts when no selected link is on screen: the first link reaching below
        the top of the window (d > 0) or the last one starting above its bottom.  None: no links."""
        lo, hi = self.sy, self.sy + self.height()
        if d > 0:
            for i, L in self._links_from(0):
                if self.tops[L.page] + L.rect.y1 * self.zoom >= lo:
                    return i
            return 0 if self._links else None
        self._scan_through(self.page_at(hi))  # links on later pages all start below the window
        for i in range(len(self._links) - 1, -1, -1):
            L = self._links[i]
            if self.tops[L.page] + L.rect.y0 * self.zoom <= hi:
                return i
        return len(self.links) - 1 if self.links else None

    def cycle(self, d):
        if self.presenting:  # only the links on the slide shown
            self._scan_through(self.slide)
            here = [i for i, L in enumerate(self._links) if L.page == self.slide]
            if not here:
                return
            if self.sel in here:
                i = here[(here.index(self.sel) + d) % len(here)]
            else:
                i = here[0] if d > 0 else here[-1]
        elif self.web_sel is not None:  # carry on from the web link picked with F
            i = self._next_to(self.web_sel, d)
            if i is None:
                return
        elif self.sel >= 0 and self.link_visible(self.sel):
            i = self._neighbour(d)
        else:
            i = self.entry_link(d)
            if i is None:
                return
        self.select_link(i, d)

    def _next_to(self, W, d):
        """The internal link after (d > 0) or before web link W in reading order, wrapping around
        the document.  None: there are no internal links."""
        at = (W.page, W.order)
        if d > 0:
            i = next((i for i, L in self._links_from(0) if (L.page, L.order) > at), None)
            return 0 if i is None and self._links else i
        self._scan_through(W.page)
        before = [i for i, L in enumerate(self._links) if (L.page, L.order) < at]
        return before[-1] if before else (len(self.links) - 1 if self.links else None)

    def select_web(self, L):
        """Select web link L: the status line shows its address and Enter opens it."""
        self.close_preview()
        self.web_sel = L
        self.update()

    def open_web(self):
        """Open the selected web link in the browser (or the mail program, for an address)."""
        url = self.web_sel.uri
        self.close_preview()
        ok = QDesktopServices.openUrl(QUrl(url))
        self.say(f"{'opening' if ok else 'cannot open'} {elide(url)}")

    def select_link(self, i, d=1):
        """Select link i and show its preview: Enter follows it, / and ? carry on from it."""
        self.sel = i
        self.sel_active = True
        self.web_sel = None
        self.build_preview(i)
        if not self.presenting:
            self.ensure_visible(self._links[i])
        self.update()
        self._step = d
        self._prefetch_timer.start(PREFETCH_MS)

    # ---- link hints (F): a label on every link on screen; typing one selects that link
    def _links_on_screen(self):
        """[(Link, index)] of the links on screen (on the slide, while presenting), internal and
        web ones, in reading order.  The index is into self._links, None for a web link."""
        if self.presenting:
            first = last = self.slide
        else:
            first, last = self.page_at(self.sy), self.page_at(self.sy + self.height())
        self._scan_through(last)
        found = [(L, i) for i, L in enumerate(self._links) if first <= L.page <= last]
        found += [(L, None) for L in self._web if first <= L.page <= last]
        if not self.presenting:
            found = [(L, i) for L, i in found if self._shown(L)]
        return sorted(found, key=lambda a: (a[0].page, a[0].order))

    def _pick(self, L, i):
        """Select a link picked with F: as / would, or a web link for Enter to open."""
        if i is None:
            self.select_web(L)
        else:
            self.select_link(i)

    def show_hints(self):
        on_screen = self._links_on_screen()
        if not on_screen:
            self.say("no links here")
        elif len(on_screen) == 1:  # nothing to choose between
            self._pick(*on_screen[0])
        else:
            self.close_preview()  # it would cover labels
            labels = hint_labels(len(on_screen))
            self.hints = [(lb, L, i) for lb, (L, i) in zip(labels, on_screen, strict=True)]
            self.hint_typed = ""
            self.update()

    def _hint_key(self, k, m, t):
        """Keys while hints are shown.  Letters type a label (one that fits no label is ignored);
        False = not ours: the hints go and the key does what it always does."""
        K = Qt.Key
        if k == K.Key_Escape or t == "F":
            self.hints = None
        elif k == K.Key_Backspace:
            if self.hint_typed:
                self.hint_typed = self.hint_typed[:-1]
            else:
                self.hints = None
        elif len(t) == 1 and t.isalpha() and not m & Qt.KeyboardModifier.ControlModifier:
            typed = self.hint_typed + t
            done = next((h for h in self.hints if h[0] == typed), None)
            if done is not None:
                self.hints = None
                self._pick(done[1], done[2])
            elif any(label.startswith(typed) for label, _, _ in self.hints):
                self.hint_typed = typed
        else:
            self.hints = None
            return False
        self.update()
        return True

    def _draw_hints(self, p):
        font, fm = mono(9, bold=True)
        p.save()
        p.setFont(font)
        typed, pad = self.hint_typed, 3
        h = fm.height() + 2
        # in reading order, so where labels of a dense [2, 5, 6, 7] overlap, each one's first
        # letter is still seen; only the letters left to type are drawn, so one press untangles them
        for label, L, _ in self.hints:
            if not label.startswith(typed) or not self._shown(L):  # the wheel moved it off
                continue
            rest = label[len(typed) :]
            r = self.link_view_rect(L)
            p.fillRect(r, HINT_LINK)
            w = fm.horizontalAdvance(rest) + 2 * pad
            # on the start of its own link: above it, a label would sit on the line before and
            # read as that line's link
            x = min(max(r.left() - 1, 2.0), self.width() - w - 2)
            y = min(max(r.center().y() - h / 2, 2.0), self.height() - h - 2)
            box = QRectF(x, y, w, h)
            p.fillRect(box, ACCENT)
            p.setPen(QPen(BG, 1))
            p.drawRect(box)
            p.setPen(HINT_FG)
            p.drawText(QPointF(x + pad, y + 1 + fm.ascent()), rest)
        p.restore()

    def _neighbour(self, d, wrap=True):
        """The link after (d > 0) or before the selected one, wrapping around the document."""
        if d > 0:
            i = next((j for j, _ in self._links_from(self.sel + 1)), None)
            return 0 if i is None and wrap else i
        if self.sel > 0:
            return self.sel - 1
        return len(self.links) - 1 if wrap else None

    def _prefetch(self):
        """Ready the next preview in the direction of the last / or ?, and the page it is on: a
        figure or an equation on a page not looked at yet takes up to a few hundred ms to find."""
        if not self.sel_active or self.presenting:
            return
        i = self._neighbour(self._step, wrap=self._link_iter is None)  # never a full scan here
        if i is None:
            return
        try:
            img, w, h, _ = self._preview_image(i)
            saved = self.sx, self.sy, self.preview
            self.preview = (img, w, h)
            self.ensure_visible(self._links[i])  # only to see where the press will scroll to
            top = self.sy
            self.sx, self.sy, self.preview = saved
            for pno in range(self.page_at(top), self.page_at(top + self.height()) + 1):
                self.page_image(pno)
        except Exception as ex:
            print(f"preview failed: {ex!r}", file=sys.stderr)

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
        L = self._links[i]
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

    def _preview_image(self, i):
        """(image, logical w, logical h, kind) of link i's preview at the current size (cached)."""
        key = (i, self.zoom, self.width(), self.height(), self.devicePixelRatioF(), self.invert)
        hit = self._pv_cache.get(key)
        if hit is None:
            L = self._links[i]
            clip, kind = self.previews.clip(L)
            s = min(max(self.zoom, PREVIEW_MIN_SCALE), 0.92 * self.width() / clip.width)
            s = max(min(s, 0.65 * self.height() / clip.height), 0.4)
            img = self.render(L.dpage, s, clip)
            dpr = img.devicePixelRatio()
            hit = self._pv_cache[key] = (img, img.width() / dpr, img.height() / dpr, kind)
            if len(self._pv_cache) > 4:
                self._pv_cache.popitem(last=False)
        return hit

    def build_preview(self, i):
        try:
            img, w, h, self.preview_kind = self._preview_image(i)
            self.preview = (img, w, h)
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

        if self.hints is not None and self._hint_key(k, m, t):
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
            elif k == K.Key_I:
                self.go_forward()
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
            elif self.web_sel is not None:
                self.open_web()
        elif k == K.Key_Escape:
            if self.num:
                self._drop_number()
            elif self.sel_active or self.web_sel is not None or self.search is None:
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
        elif t == "F":
            self.show_hints()
        elif t == "c":
            self.toggle_toc()
        elif t == "f":
            self.bar.open()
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
            state.set_dark(self.invert)
            if self.sel_active:  # the preview shown was rendered the other way
                self.build_preview(self.sel)
            self.update()
        elif t == "p":
            self.toggle_presentation()
        elif t == "v":
            self.enter_cursor()
        elif t == "V":
            self.enter_cursor(linewise=True)
        elif t == "E":
            self.inverse_search()
        elif t == "y":
            self.yank()
        elif t == "q":
            self.close()


def run(path, forward=None):
    """Open the viewer on path (the command line is read by kpdf.main); forward is a
    --synctex-forward request to carry out once the window is up."""
    # Name the app "kpdf" (X11 WM_CLASS) and tie its windows to kpdf.desktop (the Wayland app_id), so
    # docks show kpdf's name and icon; Qt would otherwise go by the interpreter's name, "python3".
    # Without kpdf.desktop installed (a uv / pipx install) the desktop portal answers that with "App
    # info not found for 'kpdf'" on every start; nothing here needs the portal, so keep it quiet.
    QLoggingCategory.setFilterRules("qt.qpa.services.warning=false")
    app = QApplication(["kpdf"])
    app.setDesktopFileName("kpdf")
    try:
        v = Viewer(path)
    except Exception as ex:
        sys.exit(f"kpdf: cannot open {path}: {ex}")
    v.show()
    if forward is not None:
        QTimer.singleShot(0, lambda: v.forward_search(forward))
    sys.exit(app.exec())
