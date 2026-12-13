"""The look every part of the window shares: colours, dark mode, the monospace font."""

from functools import cache

from PyQt6.QtGui import QColor, QFont, QFontMetrics

BG = QColor(38, 38, 38)  # behind the pages
ACCENT = QColor(140, 100, 167)  # selections, highlights and borders, everywhere


def tint(alpha):
    """ACCENT, see-through: 0 (invisible) to 255 (solid)."""
    c = QColor(ACCENT)
    c.setAlpha(alpha)
    return c


# dark mode (i): each page's lightness is inverted with its hues kept (red stays red), then a grey
# veil painted over it softens pure black / white to DARK_BG / DARK_FG
DARK_BG, DARK_FG = 28, 220
_veil = 1 - (DARK_FG - DARK_BG) / 255
DARK_VEIL = QColor(*[round(DARK_BG / _veil)] * 3, round(255 * _veil))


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
