"""Live reload: latexmk / vimtex rewrite the PDF, the viewer notices and swaps the new copy in.

Part of the viewer window (viewer.py), which calls _init_watch once and _watch_path for every PDF it
shows.  A PDF is read into memory whole (read_pdf): MuPDF reads lazily, so a PDF opened by path
would render garbage once a compile rewrites it.
"""

import os
import sys

import pymupdf as fitz
from PyQt6.QtCore import QFileSystemWatcher, QTimer

from .search import PageSearch

# a compile rewrites the PDF in a burst of file events
RELOAD_DEBOUNCE_MS = 150
RELOAD_RETRY_MS = 250  # while the file is still being written
RELOAD_MAX_TRIES = 60  # ~15 s, then wait for the next file event


def file_sig(path):
    """(mtime_ns, size), or None while the file is missing (latexmk replaces it)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def read_pdf(path, require_eof=False):
    """Open a private in-memory copy of a PDF.  require_eof rejects a file that is still being
    written, which MuPDF would otherwise 'repair' into one with pages missing."""
    with open(path, "rb") as f:
        data = f.read()
    if require_eof and b"%%EOF" not in data[-2048:]:
        raise ValueError("PDF is still being written")
    return fitz.open(stream=data, filetype="pdf")


class LiveReload:
    """Watches the PDF on screen and reloads it after a compile, keeping the view."""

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
