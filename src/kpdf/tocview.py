"""The table of contents (c): a panel on the left listing the PDF's own outline.

Part of the viewer window (viewer.py).  While it is open it takes the keys (_toc_key); digits pick an
entry by its number, through the viewer's page-number buffer.
"""

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPen

from .links import finite, named_point
from .style import ACCENT, mono, tint

TOC_FRAC, TOC_MIN_W, TOC_MAX_W = 0.3, 240, 520  # panel width: share of the window, clamped
TOC_BG = QColor(22, 22, 22, 245)
TOC_SEL = tint(120)
TOC_FG = QColor(220, 220, 240)
TOC_DIM = QColor(130, 130, 150)


class TocView:
    """The contents panel: its entries, keys and drawing."""

    def _init_toc(self):
        self.toc_open = False
        self.toc_sel = self.toc_top = 0  # selected entry, first entry on screen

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
