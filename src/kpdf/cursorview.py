"""The word cursor (v) in the window: cursor.py has the words and motions, this the rest.

Part of the viewer window (viewer.py).  A vim-style cursor on the text: v / V select from it and y
yanks; while it is shown it takes the keys it knows (_cursor_key) and follows the view.
"""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QClipboard, QPen
from PyQt6.QtWidgets import QApplication

from .style import ACCENT, tint

CURSOR_FILL = tint(60)
SELECTION = tint(85)


class CursorView:
    """Showing, moving and drawing the cursor, selecting and yanking."""

    def _init_cursor(self):
        self.cursor = None  # (page, word) of the word cursor
        self.anchor = None  # the other end of the selection
        self.linewise = False  # V
        self._want = 0.0  # x that j / k keep to, from the column's left edge (vim's curswant)
        self._pending = ""  # i / a typed while selecting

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
