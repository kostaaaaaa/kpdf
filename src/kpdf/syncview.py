"""SyncTeX in the window: vimtex's \\lv arrives over a socket, E goes back to the source.

Part of the viewer window (viewer.py); synctex.py runs the synctex command and owns the socket.
"""

import os

from PyQt6.QtCore import QProcess, QSocketNotifier, QTimer

from . import synctex
from .style import tint

SYNC = tint(70)  # what a forward search points at
SYNC_MS = 2500  # how long it stays highlighted


class SyncView:
    """Forward search (from the editor) and inverse search (E)."""

    def _init_sync(self):
        self._sync = None  # (page, [boxes]) of a forward search while it is highlighted
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._end_sync)
        self._ipc = None  # (socket, path, notifier) that forward searches arrive on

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
