"""The spotlight (Tab, F, z while presenting): the rest of the slide dims around one thing on it.

Part of the viewer window (viewer.py), for presentation mode (presentview.py).  showcase.py finds
the things on a slide (equations, figures, tables, bullets); this module picks one, dims the slide
around it and zooms in on it.  Moving the light to another thing glides there, and so does the
zoom; once zoomed in, the part of the slide on screen is rendered again at its new size, so it is
as sharp as the rest of the slide.
"""

from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QPainterPath, QPen, QTransform

from .links import hint_labels
from .linkview import HINT_FG
from .style import ACCENT, BG, mono

DIM = 0.62  # how dark the rest of the slide gets, 0..1
PAD = 4.0  # pt of room around the thing lit
RADIUS = 6.0  # px, the light's corners
FILL = 0.88  # a zoomed-in thing fills this much of the screen, across or down...
MAX_ZOOM = 4.0  # ...but is never blown up more than this
FADE_MS = 150  # the dimming coming and going
MOVE_MS = 240  # the light gliding to another thing; zooming in or out
SAMPLE = 6  # slides read to tell the deck's body font and colour


class SpotView:
    """What is lit, the keys that choose it, and drawing it."""

    spot = None  # index of the lit thing among the slide's things; None when nothing is lit
    spot_hints = None  # [(label, index)] while F's labels are shown
    spot_typed = ""  # the start of a label typed so far
    _lit = 0.0  # how far the dimming has faded in, 0..1
    _zoomed = 0.0  # how far the zoom has gone in, 0..1
    _zoom_in = False  # where z has sent the zoom (_zoomed may still be on its way)
    _glide_from = None  # the light's box (pt) when it set off for the thing lit now
    _glide_t = 1.0  # 0..1, how far it has got

    def _init_spot(self):
        self._anims = {}  # attribute -> the QVariantAnimation that moves it
        self._after = {}  # attribute -> what to do once its animation ends

    def _forget_slides(self):
        """A new document (or the same one reloaded): what was found on its slides goes, and so
        does the light."""
        self._things = {}  # slide -> [showcase.Thing], found the first time they are asked for
        self._body = None  # the deck's body font family
        self._accent = None  # the outline's colour
        self.spot_off()

    # ------------------------------------------------------------ what is on the slide
    def things(self):
        """The things on the slide shown (showcase.find), found once per slide: a few ms."""
        from . import showcase  # on first use: opening a PDF does not pay for it

        i = self.slide
        if i not in self._things:
            try:
                if self._body is None:
                    sample = range(0, self.n, max(1, self.n // SAMPLE))
                    self._body = showcase.body_family(self.doc, sorted({i, *sample}))
                self._things[i] = showcase.find(self.doc[i], self._body)
            except Exception:  # a damaged page must not take the viewer down
                self._things[i] = []
        return self._things[i]

    def _outline(self):
        """The deck's own colour, if a slide has a coloured title or progress bar; else kpdf's."""
        if self._accent is None:
            from . import showcase

            rgb = None
            for j in (self.slide, *range(min(self.n, SAMPLE))):
                try:
                    rgb = showcase.accent(self.doc[j])
                except Exception:
                    rgb = None
                if rgb:
                    break
            self._accent = QColor.fromRgbF(*rgb) if rgb else QColor(ACCENT)
        return self._accent

    # ------------------------------------------------------------ choosing what to light
    def spot_step(self, d):
        """Tab (d = 1) / Shift-Tab (d = -1): light the next / previous equation, figure or table,
        in reading order; on a slide with none, the next block of text.  After the last one the
        light goes out, so on a slide with a single equation Tab turns it on and off."""
        from .showcase import FEATURED

        things = self.things()
        order = [j for j, t in enumerate(things) if t.kind in FEATURED]
        order = order or list(range(len(things)))
        if not order:
            return
        cur = self.spot
        if cur is None:
            nxt = order[0] if d > 0 else order[-1]
        elif d > 0:
            nxt = next((j for j in order if j > cur), None)
        else:
            nxt = next((j for j in reversed(order) if j < cur), None)
        if nxt is None:
            self.spot_end()
        else:
            self.light(nxt)

    def light(self, j):
        """Light thing j: the dimming fades in, or the light glides over from the thing lit."""
        if self.spot is not None and j != self.spot:
            self._glide_from = self._box()
            self._glide_t = 0.0
            self._animate("_glide_t", 1.0, MOVE_MS)
        self.spot = j
        self._animate("_lit", 1.0, FADE_MS)  # also brings it back if it was fading out
        self.update()

    def toggle_zoom(self):
        """z: zoom in until the lit thing fills the screen, or back out.  With nothing lit, light
        what Tab would light first."""
        if self.spot is None:
            self.spot_step(1)
            if self.spot is None:
                return
        self._zoom_in = not self._zoom_in
        self._animate("_zoomed", 1.0 if self._zoom_in else 0.0, MOVE_MS)

    def spot_end(self):
        """Esc: the light fades out, zooming back out on the way, and then nothing is lit."""
        if self.spot is None:
            return
        self.spot_hints = None
        ms = MOVE_MS if self._zoomed > 0 else FADE_MS
        self._zoom_in = False
        self._animate("_zoomed", 0.0, ms)
        self._animate("_lit", 0.0, ms, after=self.spot_off)

    def spot_off(self):
        """Nothing lit, at once: another slide, leaving presentation mode, another document."""
        self._after.clear()
        for a in self._anims.values():
            a.stop()
        self.spot = self.spot_hints = self._glide_from = None
        self._lit = self._zoomed = 0.0
        self._glide_t = 1.0
        self._zoom_in = False
        self._sharp = None  # (key, QImage): the zoomed-in view, rendered at its own size
        self.update()

    def show_spot_hints(self):
        """F: label every thing on the slide; typing a label lights that thing."""
        things = self.things()
        if len(things) == 1:  # nothing to choose between
            self.light(0)
        elif things:
            self.spot_hints = list(zip(hint_labels(len(things)), range(len(things)), strict=True))
            self.spot_typed = ""
            self.update()

    def _spot_hint_key(self, k, t):
        """Keys while F's labels are shown, as with link hints: letters type a label (one that fits
        none is ignored), Backspace takes one back, Esc or F hides them.  False = not ours: the
        labels go and the key does what it always does."""
        K = Qt.Key
        if k == K.Key_Escape or t == "F":
            self.spot_hints = None
        elif k == K.Key_Backspace:
            if self.spot_typed:
                self.spot_typed = self.spot_typed[:-1]
            else:
                self.spot_hints = None
        elif len(t) == 1 and t.isalpha():
            typed = self.spot_typed + t
            done = next((j for label, j in self.spot_hints if label == typed), None)
            if done is not None:
                self.spot_hints = None
                self.light(done)
            elif any(label.startswith(typed) for label, _ in self.spot_hints):
                self.spot_typed = typed
        else:
            self.spot_hints = None
            return False
        self.update()
        return True

    # ------------------------------------------------------------ animation
    def _animate(self, attr, end, ms, after=None):
        """Move self.<attr> to end over ms, repainting on the way; then call after, if given.  A
        new move of the same attribute takes over from where the last one got to."""
        a = self._anims.get(attr)
        if a is None:
            a = self._anims[attr] = QVariantAnimation(self)
            a.setEasingCurve(QEasingCurve.Type.OutCubic)
            a.valueChanged.connect(lambda v, attr=attr: self._animated(attr, v))
            a.finished.connect(lambda attr=attr: self._animation_ended(attr))
        self._after.pop(attr, None)
        a.stop()
        start = getattr(self, attr)
        if abs(start - end) < 1e-6:
            setattr(self, attr, end)
            if after is not None:
                after()
            return
        self._after[attr] = after
        a.setDuration(ms)
        a.setStartValue(float(start))
        a.setEndValue(float(end))
        a.start()

    def _animated(self, attr, v):
        setattr(self, attr, float(v))
        self.update()

    def _animation_ended(self, attr):
        after = self._after.pop(attr, None)
        if after is not None:
            after()

    # ------------------------------------------------------------ geometry
    def _box(self):
        """The light's box on the slide, in pt: around the lit thing, or on its way there."""
        r = self.things()[self.spot].rect
        box = (r.x0 - PAD, r.y0 - PAD, r.x1 + PAD, r.y1 + PAD)
        if self._glide_from is not None and self._glide_t < 1.0:
            t = self._glide_t
            box = tuple(a + (b - a) * t for a, b in zip(self._glide_from, box, strict=True))
        return box

    def spot_transform(self):
        """The zoom, as a transform of the window (none until z): the light's box is scaled up
        about its centre and moved to the middle of the screen."""
        if self.spot is None or self._zoomed <= 0.0:
            return QTransform()
        box = self.view_rect(self.slide, *self._box())
        win = QRectF(self.rect())
        full = min(FILL * win.width() / box.width(), FILL * win.height() / box.height(), MAX_ZOOM)
        s = 1.0 + (max(full, 1.0) - 1.0) * self._zoomed
        c = box.center()
        to = c + (win.center() - c) * self._zoomed
        return QTransform().translate(to.x(), to.y()).scale(s, s).translate(-c.x(), -c.y())

    # ------------------------------------------------------------ drawing
    # viewer.paintEvent calls draw_sharp and draw_spot for the slide, under spot_transform
    def draw_sharp(self, p, i, r):
        """Once zoomed in, the part of slide i (at r in the window) that is on screen, rendered at
        the zoomed size over the slide's own image, which would look blurred blown up.  Rendered
        once per view (some 10-30 ms) and kept."""
        if self._zoomed < 1.0 or self._glide_t < 1.0:
            return
        tr = self.spot_transform()
        s = tr.m11()
        seen = tr.inverted()[0].mapRect(QRectF(self.rect())) & r
        if s <= 1.01 or seen.isEmpty():
            return
        z = self.zoom
        clip = (
            (seen.left() - r.left()) / z,
            (seen.top() - r.top()) / z,
            (seen.right() - r.left()) / z,
            (seen.bottom() - r.top()) / z,
        )
        key = (i, *(round(v, 2) for v in clip), round(s, 4), self.invert, self.devicePixelRatioF())
        if self._sharp is None or self._sharp[0] != key:
            self._sharp = (key, self.render(i, z * s, clip=clip))
        p.drawImage(seen, self._sharp[1])

    def draw_spot(self, p, i, r):
        """Slide i (at r in the window) dimmed around the light, and the light's outline."""
        box = self.view_rect(i, *self._box())
        dim = QPainterPath()
        dim.setFillRule(Qt.FillRule.OddEvenFill)  # the slide, with the light's box cut out of it
        dim.addRect(r)
        dim.addRoundedRect(box, RADIUS, RADIUS)
        p.fillPath(dim, QColor(0, 0, 0, round(255 * DIM * self._lit)))
        colour = QColor(self._outline())
        colour.setAlphaF(self._lit)
        pen = QPen(colour, 2.0)
        pen.setCosmetic(True)  # 2 px however far zoomed in
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(box, RADIUS, RADIUS)

    def draw_spot_hints(self, p):
        """F's labels, each just above the top left corner of its thing, which is outlined."""
        font, fm = mono(9, bold=True)
        tr = self.spot_transform()
        things = self.things()
        colour = self._outline()
        typed, pad = self.spot_typed, 3
        h = fm.height() + 2
        p.save()
        p.setFont(font)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for label, j in self.spot_hints:
            if not label.startswith(typed):
                continue
            r = tr.mapRect(self.view_rect(self.slide, *things[j].rect)).adjusted(-2, -2, 2, 2)
            p.setPen(QPen(colour, 1.0, Qt.PenStyle.DashLine))
            p.drawRect(r)
            rest = label[len(typed) :]
            w = fm.horizontalAdvance(rest) + 2 * pad
            x = min(max(r.left(), 2.0), self.width() - w - 2)
            y = min(max(r.top() - h, 2.0), self.height() - h - 2)
            box = QRectF(x, y, w, h)
            p.fillRect(box, colour)
            p.setPen(QPen(BG, 1))
            p.drawRect(box)
            p.setPen(HINT_FG)
            p.drawText(QPointF(x + pad, y + 1 + fm.ascent()), rest)
        p.restore()
