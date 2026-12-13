"""Links in the window: / and ? cycle through them with a preview, F labels them, Enter follows.

Part of the viewer window (viewer.py).  links.py finds a PDF's links and preview.py what a preview
shows.  Links are scanned a page at a time in idle time, and / and ? scan ahead only as far as they
need; after every press the next preview is prepared while you read.
"""

import sys
from collections import OrderedDict

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QPen

from .links import hint_labels
from .preview import ENTRY_LABEL_RE
from .style import ACCENT, BG, DARK_VEIL, elide, mono, tint

PREVIEW_MIN_SCALE = 1.3  # previews are rendered at least this readable
PREFETCH_MS = 40  # after / or ?, wait this long (the screen is painted) and ready the next preview
LINK_FILL = tint(90)  # the selected link
HINT_LINK = tint(55)  # a link that has a hint label (F)
HINT_FG = QColor(255, 255, 255)


class LinkView:
    """Scanning, cycling, hints, previews and following links."""

    def _init_links(self):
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

    def link_view_rect(self, L):
        r = L.rect
        return self.view_rect(L.page, r.x0, r.y0, r.x1, r.y1)

    def close_preview(self):
        self.sel_active = False
        self.web_sel = None
        self.preview = None
        self.preview_kind = ""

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

    def _selected(self):
        """The link selected with / ? or F (None for a web link: see web_sel)."""
        return (
            self._links[self.sel] if self.sel_active and 0 <= self.sel < len(self._links) else None
        )

    def _draw_link(self, p):
        """The selected link, boxed, and its preview beside it: below if it fits, else above."""
        link = self._selected()
        chosen = link or self.web_sel
        if chosen is None:
            return
        r = self.link_view_rect(chosen)
        p.fillRect(r, LINK_FILL)
        p.setPen(QPen(ACCENT, 1.5))
        p.drawRect(r)
        if link is None or self.preview is None or not self._shown(link):
            return
        vw, vh = self.width(), self.height()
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

    def _link_status(self):
        """The status line's part for the selected link ("link 3/40 -> p.12 cite"), or ""."""
        link = self._selected()
        if link is not None:
            kind = f" {self.preview_kind}" if self.preview_kind else ""
            more = "+" if self._link_iter is not None else ""  # still being scanned
            return f" link {self.sel + 1}/{len(self._links)}{more} -> p.{link.dpage + 1}{kind} "
        if self.web_sel is not None:
            return f" link -> {elide(self.web_sel.uri)} "
        return ""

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
