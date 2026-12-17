"""The viewer window: the pages, scrolling, zoom, rendering, the status line and the keymap.

Each feature's part of the window lives in a module of its own, mixed into Viewer:

    linkview.py     / ? Tab F Enter y: links, their previews and hints
    searchview.py   f n N: text search
    cursorview.py   v V y: the word cursor
    tocview.py      c: the table of contents
    presentview.py  p: presentation mode
    spotview.py     Tab F z while presenting: the spotlight
    syncview.py     E and --synctex-forward: SyncTeX
    livereload.py   reloading the PDF after a compile

They share the window's state through self.  The keymap (_key) and the painting (paintEvent) stay
here, so every key and everything drawn can be found in one place; helptext.py lists the keys.
"""

import bisect
import os
import sys
from collections import OrderedDict

import pymupdf as fitz
from PyQt6.QtCore import QLoggingCategory, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from . import state
from .cursor import PageText
from .cursorview import CursorView
from .helpview import draw_help
from .helpview import layout as help_layout
from .hotbar import Hotbar
from .links import finite, iter_page_links
from .linkview import LinkView
from .livereload import LiveReload, file_sig, read_pdf
from .presentview import PresentView
from .preview import Previews
from .searchview import SearchView
from .spotview import SpotView
from .style import BG, DARK_VEIL, mono
from .syncview import SyncView
from .tocview import TocView

GAP = 12  # px between pages
STEP = 70  # px per h/j/k/l press
ZOOM_STEP = 1.1
NUM_TIMEOUT_MS = 450  # wait this long for another digit of a page number
CACHE_BYTES = 512 * 1024 * 1024  # rendered pages kept
STATUS_BG, STATUS_FG = QColor(0, 0, 0, 180), QColor(230, 230, 230)
FLASH_MS = 1800  # status messages ("yanked 12 words")
HISTORY_MAX = 100  # places Backspace / Ctrl-o can go back to

# the cursor's words spell ligatures out, so a yanked "ﬁ" pastes as "fi"
WORD_FLAGS = fitz.TEXTFLAGS_WORDS & ~fitz.TEXT_PRESERVE_LIGATURES


class Viewer(
    LinkView, SearchView, CursorView, TocView, PresentView, SpotView, SyncView, LiveReload, QWidget
):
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
        self.history = []  # places to go back to (Backspace / Ctrl-o)
        self.future = []  # places gone back from (Ctrl-i)
        self.num = ""  # digits typed so far
        self.num_timer = QTimer(self)
        self.num_timer.setSingleShot(True)
        self.num_timer.timeout.connect(self.commit_number)
        self.help = False
        self.flash = ""
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._end_flash)
        self._hotbar = None  # the PDF hotbar, made on the first Ctrl-\ (see hotbar)
        self._painted = False  # idle work waits for the first paint, see paintEvent
        self._init_links()
        self._init_search()
        self._init_cursor()
        self._init_toc()
        self._init_spot()
        self._init_sync()

        self._use_doc(doc)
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
        if self._painted:  # a reload or the hotbar; on opening, the first paint starts this
            QTimer.singleShot(0, self._pump_links)
        self.sel = -1
        self.hints = None
        self.close_preview()
        self._pv_cache.clear()
        self._toc = None
        self._forget_slides()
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

    # ---- status messages ("yanked 3 words"), shown on the status line for a moment
    def say(self, msg):
        self.flash = msg
        self._flash_timer.start(FLASH_MS)
        self.update()

    def _end_flash(self):
        self.flash = ""
        self.update()

    # ---- the PDF hotbar (Ctrl-\, hotbar.py), made on first use: it lists the PDF's folder
    @property
    def hotbar(self):
        if self._hotbar is None:
            self._hotbar = Hotbar(self)
        return self._hotbar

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
        if self._hotbar is not None:
            self._hotbar.resize_to_parent()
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
                lit = self.presenting and self.spot is not None
                if lit:  # the spotlight (spotview.py): the slide zoomed in, the rest dimmed
                    p.save()
                    p.setTransform(self.spot_transform())
                p.drawImage(r, self.page_image(i))
                if lit:
                    self.draw_sharp(p, i, r)
                if self.invert:
                    p.fillRect(r, DARK_VEIL)
                if self.search is not None:
                    self._draw_hits(p, i)
                if self._sync is not None and self._sync[0] == i:
                    self._draw_sync(p)
                if self.cursor is not None:
                    self._draw_cursor(p, i)
                if lit:
                    self.draw_spot(p, i, r)
                    p.restore()
            i += 1

        self._draw_link(p)
        if self.hints is not None:
            self._draw_hints(p)
        if self.spot_hints is not None:
            self.draw_spot_hints(p)
        if self.toc_open:
            self._draw_toc(p)
        self._draw_status(p)
        if self.help:
            draw_help(p, QRectF(self.rect()))

        if not self._painted:  # the window is up: idle work may start now, never before it
            self._painted = True
            QTimer.singleShot(0, self._pump_links)
            QTimer.singleShot(0, self._warm_help)

    def _draw_status(self, p):
        """The status line at the bottom left: page, zoom, then whatever is going on."""
        if self.presenting:  # zen: only a page number being typed is shown
            txt = f" :{self.num} " if self.num else ""
        else:
            txt = f" {self.current_page() + 1}/{self.n}  {int(self.zoom * 100)}% "
            if self.num:
                txt += f" :{self.num} "
            txt += self._link_status()
            if self.hints is not None:
                txt += f" -- HINT {self.hint_typed} -- " if self.hint_typed else " -- HINT -- "
            if self.cursor is not None:
                mode = "VISUAL" if self.anchor is not None else "CURSOR"
                txt += (
                    f" -- {mode}{' LINE' if self.anchor is not None and self.linewise else ''} -- "
                )
            if self.flash:
                txt += f" {self.flash} "
        if txt:
            font, fm = mono(10)
            p.setFont(font)
            bar = QRectF(0, self.height() - 22, fm.horizontalAdvance(txt) + 8, 22)
            p.fillRect(bar, STATUS_BG)
            p.setPen(STATUS_FG)
            p.drawText(bar, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)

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
        del self.history[:-HISTORY_MAX]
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
                self.hotbar.toggle()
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
