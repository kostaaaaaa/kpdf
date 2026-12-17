"""What is on a slide, for the spotlight in presentation mode (Tab, F, z).  No Qt in here.

find() lists the things on a slide in reading order:

* equations: display rows set mostly in math fonts, or in a font family other than the body
  text's (a sans deck's math digits come from the serif font), with the fraction bars between them;
* figures: raster images and drawings (TikZ, quantikz, plots), joined by the thin lines that touch
  them (a circuit's wires), with the labels on and beside them and a "Fig. 3: ..." caption below;
* tables: two or more horizontal rules with the same ends (booktabs) and the text between them;
* text: a bullet with its wrapped lines, or a paragraph.

The frame of the slide is left out: full-width bars along the top and bottom edges (frame title,
footline, progress bar) with everything on them, and small stray marks (navigation symbols).  A
bullet drawn as a small shape (the Madrid theme's balls) starts a bullet just as a "▶" does.

All of it is read from where things are drawn, not from the LaTeX, so it is a good guess rather
than a certainty.  A slide takes a few milliseconds, so it is done when the spotlight is first
asked for on that slide.
"""

import re
from collections import Counter, namedtuple

import pymupdf as fitz

Thing = namedtuple("Thing", "kind rect")  # kind: equation | figure | table | text; rect in pt
FEATURED = ("equation", "figure", "table")  # what Tab steps through (text when a slide has none)

MATH_FONT = re.compile(
    r"CMMI|CMSY|CMEX|MSAM|MSBM|NewTXMI|txsy|txex|txmia|pxmi|pxsy|pxex|rsfs|eufm|esint|Math", re.I
)
MONO_FONT = re.compile(r"Mono|Courier|CMTT|Typewriter|Inconsolata", re.I)  # code, not math
BULLET = re.compile(r"\s*([▶►•‣◦∙–-]|\d+(\.\d+)*\.?\s|\[\d+\]|\(\w\))")
CAPTION = ("Fig", "Figure", "Tab", "Table")
THIN = 2.0  # pt: a drawing thinner than this is a line (a wire, a rule, a fraction bar)
SMALL = 24.0  # pt: a figure smaller than this both ways is a stray mark (a bullet, navigation)
NO_IMAGES = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES  # text only: skip the image data


def _family(font):
    """'ABCDEF+LMSans10-Bold' -> 'LMSans': a font's family, without subset tag, size or style."""
    return re.sub(r"\d+.*$|-.*$", "", font.split("+")[-1])


def _mathy(font, body):
    if MATH_FONT.search(font):
        return True
    family = _family(font)
    return family != body and not MONO_FONT.search(family)


def _spans(page):
    for block in page.get_text("dict", flags=NO_IMAGES)["blocks"]:
        for line in block.get("lines", ()):
            yield line, [s for s in line["spans"] if s["text"].strip()]


def body_family(doc, pages):
    """The font family most of the text on these pages is set in, math fonts aside: the deck's
    body font, against which an equation's fonts stand out."""
    count = Counter()
    for pno in pages:
        for _, spans in _spans(doc[pno]):
            for s in spans:
                if not MATH_FONT.search(s["font"]):
                    count[_family(s["font"])] += len(s["text"])
    return count.most_common(1)[0][0] if count else ""


def _bars(page, drawings=None):
    """The frame: drawings along the top and bottom edges that together span the page (a title
    bar; a footline, which may be three boxes side by side), a page-sized background aside.
    Returns (fill colours of the edge drawings, y where the top bars end, y where the bottom
    ones start)."""
    w, h = page.rect.width, page.rect.height
    fills, edge = [], {True: [], False: []}  # at the top / at the bottom
    for d in page.get_drawings() if drawings is None else drawings:
        r = d["rect"]
        if r.height >= 0.3 * h or r.width < 0.1 * w or not (r.y0 <= 1 or r.y1 >= h - 1):
            continue
        if d.get("fill"):
            fills.append(d["fill"])
        edge[r.y0 <= 1].append(r)
    top = bottom = None
    for at_top, rects in edge.items():
        covered, x = 0.0, 0.0  # how much of the width the rects span together
        for r in sorted(rects, key=lambda r: r.x0):
            covered += max(0.0, r.x1 - max(r.x0, x))
            x = max(x, r.x1)
        if covered >= 0.9 * w:
            if at_top:
                top = max(r.y1 for r in rects)
            else:
                bottom = min(r.y0 for r in rects)
    return fills, top or 0.0, bottom or h


def accent(page):
    """The deck's own colour (its title or progress bar), for the spotlight's outline: of the fills
    along the top and bottom edges, the most colourful and bright, as (r, g, b) in 0..1; None if
    the slide has no coloured bar.  Greys, pastels and near-blacks do not count."""
    best, best_score = None, 0.0
    for fill in _bars(page)[0]:
        if len(fill) != 3:
            continue
        hi, lo = max(fill), min(fill)
        saturation = (hi - lo) / hi if hi else 0.0
        if saturation >= 0.25 and hi >= 0.3 and saturation * hi > best_score:
            best, best_score = tuple(fill), saturation * hi
    return best


def _grow(r, d):
    return fitz.Rect(r.x0 - d, r.y0 - d, r.x1 + d, r.y1 + d)


def _merge(rects, pad):
    """Rectangles that touch, once grown by pad, merged into one, until none touch."""
    out = [fitz.Rect(r) for r in rects]
    merged = True
    while merged:
        merged, kept = False, []
        for r in out:
            for k, o in enumerate(kept):
                if _grow(o, pad).intersects(r):
                    kept[k] = o | r
                    merged = True
                    break
            else:
                kept.append(r)
        out = kept
    return out


def _rows(page, body, top, bottom):
    """The text between the bars, as visual rows: the pieces of one line side by side (text broken
    around inline math, the parts of a fraction) are joined first.  Each row is a dict with its
    rect, its text and whether it is mostly math."""
    pieces = []
    for line, spans in _spans(page):
        r = fitz.Rect(line["bbox"])
        if not spans or not top < (r.y0 + r.y1) / 2 < bottom:
            continue
        n = sum(len(s["text"]) for s in spans)
        m = sum(len(s["text"]) for s in spans if _mathy(s["font"], body))
        text = "".join(s["text"] for s in line["spans"])  # the spaces can be spans of their own
        pieces.append([r, text, n, m])
    rows = []
    for r, text, n, m in sorted(pieces, key=lambda p: p[0].x0):
        for row in rows:
            q = row[0]
            overlap = min(q.y1, r.y1) - max(q.y0, r.y0)
            if overlap >= 0.5 * min(q.height, r.height) and r.x0 - q.x1 < 8:
                row[0], row[1], row[2], row[3] = q | r, f"{row[1]} {text}", row[2] + n, row[3] + m
                break
        else:
            rows.append([r, text, n, m])
    return [
        {"rect": r, "text": t, "math": m >= 0.5 * n and not BULLET.match(t), "used": False}
        for r, t, n, m in rows
    ]


def _shapes(page, drawings, top, bottom):
    """The drawings and images between the bars: (shapes, lines), lines being the thin ones.  A
    stroked line has no area, and PyMuPDF treats an empty rect as touching nothing, so each line
    gets half a point on either side."""
    w, h = page.rect.width, page.rect.height
    shapes, lines = [], []
    for im in page.get_image_info():
        r = fitz.Rect(im["bbox"])
        if r.width * r.height < 0.8 * w * h and top < (r.y0 + r.y1) / 2 < bottom:
            shapes.append(r)
    for d in drawings:
        r = fitz.Rect(d["rect"])
        if r.width >= 0.9 * w or not top < (r.y0 + r.y1) / 2 < bottom:
            continue
        if r.height < 1:
            r.y0, r.y1 = r.y0 - 0.5, r.y1 + 0.5
        if r.width < 1:
            r.x0, r.x1 = r.x0 - 0.5, r.x1 + 0.5
        (lines if min(r.width, r.height) < THIN else shapes).append(r)
    return shapes, lines


def _tables(rows, shapes, lines):
    """Two or more horizontal rules with the same ends (the same line drawn twice is one rule)
    that touch no other drawing: a table, taking in the text that crosses it.  (A circuit's wires
    have the same ends too, but gates and controls sit on them.)  Its rules are taken out of
    lines."""
    groups = []
    for r in lines:
        if r.height >= THIN or r.width <= 30:
            continue
        for g in groups:
            if abs(g[0].x0 - r.x0) < 2 and abs(g[0].x1 - r.x1) < 2:
                if all(abs(q.y0 - r.y0) > 3 for q in g):
                    g.append(r)
                break
        else:
            groups.append([r])
    found = []
    for g in groups:
        ends = (g[0].x0, g[0].x1)
        others = [o for o in shapes + lines if abs(o.x0 - ends[0]) >= 2 or abs(o.x1 - ends[1]) >= 2]
        if len(g) < 2 or any(_grow(r, 1).intersects(o) for r in g for o in others):
            continue
        box = fitz.Rect(g[0])
        for r in g[1:]:
            box |= r
        for row in rows:
            if box.intersects(row["rect"]):
                row["used"] = True
        lines[:] = [r for r in lines if abs(r.x0 - ends[0]) >= 2 or abs(r.x1 - ends[1]) >= 2]
        found.append(Thing("table", box))
    return found


def _figures(rows, shapes, lines):
    """(figures, marks).  Shapes merge with each other and with the lines that touch them; what
    is left thin is a lone line (a fraction bar, an underline), what is small is a mark."""
    figures, marks = [], []
    for f in _merge(shapes + lines, 4):
        if min(f.width, f.height) < THIN:
            continue
        if max(f.width, f.height) < SMALL:
            marks.append(f)
            continue
        near = _grow(f, 6)
        for row in rows:  # labels: on the figure, or short ones beside it (a circuit's kets)
            r = row["rect"]
            if row["used"] or not near.intersects(r):
                continue
            if (f & r).get_area() > 0.6 * r.get_area() or r.width < 0.4 * f.width:
                row["used"] = True
                f |= r
        caption = [
            row
            for row in rows
            if not row["used"]
            and 0 <= row["rect"].y0 - f.y1 < 14
            and row["text"].lstrip().startswith(CAPTION)
        ]
        while caption:  # the caption, and the lines it wraps onto
            for row in caption:
                row["used"] = True
                f |= row["rect"]
            caption = [r for r in rows if not r["used"] and 0 <= r["rect"].y0 - f.y1 < 4]
        figures.append(Thing("figure", f))
    return figures, marks


def _equations(rows):
    found = []
    for eq in _merge([r["rect"] for r in rows if r["math"] and not r["used"]], 5):
        for row in rows:
            if row["math"] and not row["used"] and eq.intersects(row["rect"]):
                row["used"] = True
        found.append(Thing("equation", eq))
    return found


def _beside(r, marks):
    """A small mark just left of row r, on its line: a bullet drawn as a shape."""
    for m in marks:
        if m.x1 <= r.x0 + 1 and r.x0 - m.x1 < 15 and min(m.y1, r.y1) > max(m.y0, r.y0):
            return m
    return None


def _above(r, blocks):
    """The block of text that row r carries on: the one ending just above it (tightly set lines
    overlap a little), starting no further right than r does."""
    for b in reversed(blocks):
        if -0.4 * r.height <= r.y0 - b[1].y1 < 6 and b[0].x0 - 4 <= r.x0 < b[0].x1:
            return b
    return None


def _text(rows, marks):
    """Bullets and paragraphs.  A row starts a bullet if it begins with a bullet character or a
    mark sits just left of it; any other row carries on the block right above it, if any."""
    blocks = []  # [rect, its last row's rect]
    for row in sorted(rows, key=lambda row: (row["rect"].y0, row["rect"].x0)):
        if row["used"]:
            continue
        r = fitz.Rect(row["rect"])
        mark = _beside(r, marks)
        if mark is not None:
            r |= mark
        elif not BULLET.match(row["text"]) and (b := _above(r, blocks)) is not None:
            b[0] |= r
            b[1] = r
            continue
        blocks.append([r, r])
    return [Thing("text", b[0]) for b in blocks]


def _reading_order(things):
    """Top to bottom; things whose tops are within a line of each other, left to right."""
    out, row = [], []
    for t in sorted(things, key=lambda t: t.rect.y0):
        if row and t.rect.y0 - row[0].rect.y0 > 8:
            out += sorted(row, key=lambda t: t.rect.x0)
            row = []
        row.append(t)
    return out + sorted(row, key=lambda t: t.rect.x0)


def find(page, body):
    """The things on a slide worth a spotlight, in reading order (see the module docstring);
    body is the deck's body font family, from body_family."""
    drawings = page.get_drawings()
    _, top, bottom = _bars(page, drawings)
    rows = _rows(page, body, top, bottom)
    shapes, lines = _shapes(page, drawings, top, bottom)
    things = _tables(rows, shapes, lines)
    figures, marks = _figures(rows, shapes, lines)
    things += figures + _equations(rows) + _text(rows, marks)
    return _reading_order([Thing(t.kind, t.rect & page.rect) for t in things])
