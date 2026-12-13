"""Text search (f, n, N) in the window: search.py has the engine, searchbar.py the box.

Part of the viewer window (viewer.py).  Matches are counted in idle time for the "3/12" in the box,
and drawn over the pages by _draw_hits.
"""

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QPen

from .search import PageSearch
from .searchbar import SearchBar
from .style import ACCENT

HIT = QColor(255, 220, 0, 95)  # search match
HIT_CUR = QColor(255, 140, 0, 150)  # the match n / N is on


class SearchView:
    """The search box, stepping through matches and drawing them."""

    def _init_search(self):
        self.search = None  # PageSearch while searching
        self.s_cur = None  # (page, index) of the current match
        self._s_wrapped = False
        self._bar = None  # the search box, made on the first f (see bar)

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
