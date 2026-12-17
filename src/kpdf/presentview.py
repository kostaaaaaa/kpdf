"""Presentation mode (p): fullscreen, one slide at a time, nothing to resize.

Part of the viewer window (viewer.py).  While presenting, the history lists hold slide numbers; the
normal ones are put aside and come back when presenting ends.  The spotlight (Tab, F, z) is
spotview.py's; its keys come in here.
"""

from PyQt6.QtCore import Qt, QTimer


class PresentView:
    """Entering and leaving presentation mode, and the keys that mean something else in it."""

    presenting = False
    slide = 0  # the slide shown while presenting
    _wheel = 0.0  # wheel delta collected towards one slide flip
    _leave_page = None  # page to put back at the top once the window has its size back

    def toggle_presentation(self):
        if self.presenting:
            self._leave_presentation()
        else:
            self._enter_presentation()

    def _enter_presentation(self):
        if self._hotbar is not None and self._hotbar.isVisible():  # no hotbar while presenting
            self._hotbar.hide()
            self.setFocus()
        self.leave_cursor()  # a slide never scrolls: no cursor
        self._pres_saved = (self.fit, self.zoom, self.history, self.future, self.isMaximized())
        self.history, self.future = [], []  # while presenting, both hold slide numbers
        self.close_preview()
        self.close_search()  # no search while presenting: its matches would mark the slides
        self.slide = self.current_page()
        self.presenting = True
        self.fit = "p"
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.showFullScreen()
        self.show_slide(self.slide, push=False)  # the resize that follows refits to the real size

    def _leave_presentation(self, restore_window=True):
        fit, zoom, self.history, self.future, was_maximized = self._pres_saved
        page = self.slide
        self.spot_off()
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
        if i != self.slide:  # the spotlight belongs to the slide it was on
            self.spot_off()
        self.close_preview()
        self.slide = i
        self.zoom = self._slide_zoom(i)
        self.relayout()
        self.update()

    def _presentation_key(self, k, t, shift):
        """Keys that mean something else while presenting. True = handled here."""
        K = Qt.Key
        if self.spot_hints is not None and self._spot_hint_key(k, t):
            return True
        if k == K.Key_Tab:  # the spotlight (spotview.py); / and ? still cycle the links
            self.spot_step(1)
        elif k == K.Key_Backtab:
            self.spot_step(-1)
        elif t == "F":
            self.show_spot_hints()
        elif t == "z":
            self.toggle_zoom()
        elif k == K.Key_Escape and self.spot is not None and not self.num:
            self.spot_end()
        elif (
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
        elif t == "f":
            pass  # no search while presenting: F is the spotlight's
        else:
            return False
        return True
