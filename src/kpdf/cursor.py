"""The word cursor (v): a page's words in reading order, the motions over them, and the text of a
selection.  No Qt in here; the viewer draws the cursor and turns keys into these calls.

Reading order is rebuilt from the geometry instead of being taken from the content stream: LaTeX
writes the running header, figure labels and table cells in whatever order suits it, and journals
often put the page footer first.  MuPDF's lines are sorted top to bottom in bands; inside a band of a
two-column page the whole left column comes before the right one, and a line that crosses the gutter
(a title, an abstract, a wide table, a running header or footer) closes the band.  Lines on one
baseline (table cells, inline math set apart) become a single row, read left to right.

A position is ``(page, index)``: the index of a word in its page's reading order.  Positions compare
in document order, so ``sorted((a, b))`` gives the two ends of a selection.
"""

import re
from collections import OrderedDict

Word = tuple[float, float, float, float, str]  # x0, y0, x1, y1 (pt, top-left origin), text
Row = tuple[int, int, float]  # words [start, end) of one visual line, left edge of its column
Pos = tuple[int, int]  # (page, index of the word in that page's reading order)

SLACK = 2.0  # pt a line may reach past the middle of the gutter and still be in one column
SIDE_BY_SIDE = 5  # long lines level with a long line in the other half: the page has two columns
MAX_PAGES = 64  # pages whose words are kept
SKIP_PAGES = 25  # pages without text (scans, full-page figures) a motion crosses looking for some
SENTENCE_WORDS = 400  # a sentence motion never looks further than this

OPENERS, CLOSERS = "([{\"'“‘", ")]}\"'”’"
END_RE = re.compile(r"[.!?][)\]}\"'”’]*$")
INITIAL_RE = re.compile(r"^[A-Z]\.$")  # "A." in "A. Author": an initial, not a full stop
# words that end in a full stop without ending the sentence (compared lowercased)
ABBREV = frozenset(
    "e.g. i.e. cf. vs. al. fig. figs. eq. eqs. eqn. ref. refs. sec. secs. tab. thm. lem. prop. "
    "def. cor. app. appx. ch. no. nos. vol. pp. approx. resp. dr. mr. mrs. ms. prof. st.".split()
)


def _vertical(w):
    """A rotated word, e.g. the arXiv stamp in the left margin: much taller than it is wide."""
    return len(w[4]) >= 3 and (w[3] - w[1]) > 2.5 * (w[2] - w[0])


def _pct(xs, q):
    xs = sorted(xs)
    return xs[round(q * (len(xs) - 1))]


def two_columns(boxes, width):
    """(middle of the gutter, left edge of the left column, of the right column), or None.

    A page has two columns when long lines stand side by side, level with each other, on several
    rows: something a one-column page never shows, however much a full-width title and abstract
    (a first page) or a wide table add to it.  Edges are percentiles, so a stray line cannot move
    them."""
    long_ = [b for b in boxes if b[2] - b[0] >= 0.25 * width]
    left = [b for b in long_ if b[2] <= 0.55 * width]
    right = [b for b in long_ if b[0] >= 0.45 * width]
    level = sum(any(min(a[3], b[3]) > max(a[1], b[1]) for b in right) for a in left)
    if level < SIDE_BY_SIDE:
        return None
    lx1, rx0 = _pct([b[2] for b in left], 0.9), _pct([b[0] for b in right], 0.1)
    if lx1 >= rx0:
        return None
    return (lx1 + rx0) / 2, _pct([b[0] for b in left], 0.1), rx0


def reading_order(raw, width) -> tuple[list[Word], list[Row]]:
    """Order the words of a page.

    raw:   page.get_text("words") tuples (x0, y0, x1, y1, text, block, line, word).
    width: the page's width in pt.
    """
    lines: dict[tuple, list] = {}
    for w in raw:
        lines.setdefault((w[5], w[6]), []).append(w)

    boxes = []  # (x0, y0, x1, y1, words) of each line
    for ws in lines.values():
        if not any(_vertical(w) for w in ws):
            boxes.append(
                (
                    min(w[0] for w in ws),
                    min(w[1] for w in ws),
                    max(w[2] for w in ws),
                    max(w[3] for w in ws),
                    ws,
                )
            )
    cols = two_columns(boxes, width)
    split, edges = (cols[0], cols[1:]) if cols else (None, (0.0, 0.0))
    # Body text is where the long lines are; a running header above it or a footer below it
    # counts as crossing the gutter, so it comes first / last instead of inside a column.
    long_ = [b for b in boxes if b[2] - b[0] >= 0.25 * width] or boxes
    top, bottom = min((b[1] for b in long_), default=0), max((b[3] for b in long_), default=0)

    items = []  # (y0, y1, side, words); side 0 / 1 = left / right column, -1 = across the gutter
    for x0, y0, x1, y1, ws in boxes:
        if split is None or x1 <= split + SLACK:
            side = 0
        elif x0 >= split - SLACK:
            side = 1
        else:
            side = -1
        if split is not None and (y1 <= top or y0 >= bottom):
            side = -1
        items.append((y0, y1, side, ws))
    items.sort(key=lambda it: it[0] + it[1])

    ordered, band = [], ([], [])
    for it in items:
        if it[2] < 0:  # across the gutter: everything above it in both columns comes first
            ordered += band[0] + band[1] + [it]
            band = ([], [])
        else:
            band[it[2]].append(it)
    ordered += band[0] + band[1]

    rows = []  # [first line's y0, y1, side, words]
    for y0, y1, side, ws in ordered:
        if rows and rows[-1][2] == side:
            r0, r1 = rows[-1][0], rows[-1][1]
            overlap = min(r1, y1) - max(r0, y0)
            # Same baseline.  A tall line (a drop cap, a big operator) may join a row, but a row
            # that starts with one does not take in the lines it towers over.
            if overlap >= 0.5 * min(r1 - r0, y1 - y0) and r1 - r0 < 2.5 * (y1 - y0):
                rows[-1][3] += ws
                continue
        rows.append([y0, y1, side, list(ws)])

    words: list[Word] = []
    out: list[Row] = []
    for _, _, side, ws in rows:
        start = len(words)
        words += [(w[0], w[1], w[2], w[3], w[4]) for w in sorted(ws, key=lambda w: w[0])]
        out.append((start, len(words), edges[1] if side == 1 else edges[0]))
    return words, out


class PageText:
    """The words of a document, page by page on demand (a small LRU), and motions over them."""

    def __init__(self, doc, flags):
        self.doc = doc
        self.flags = flags
        self.n = doc.page_count
        self._pages: OrderedDict[int, tuple] = OrderedDict()

    def page(self, pno) -> tuple[list[Word], list[Row], list[int]]:
        """(words, rows, row_of) of a page; row_of[i] is the row word i sits on."""
        hit = self._pages.get(pno)
        if hit is not None:
            self._pages.move_to_end(pno)
            return hit
        page = self.doc[pno]
        raw = page.get_text("words", flags=self.flags)
        words, rows = reading_order(raw, page.rect.width) if raw else ([], [])
        row_of = [r for r, (a, b, _) in enumerate(rows) for _ in range(a, b)]
        hit = self._pages[pno] = (words, rows, row_of)
        if len(self._pages) > MAX_PAGES:
            self._pages.popitem(last=False)
        return hit

    def words(self, pno) -> list[Word]:
        return self.page(pno)[0]

    def word(self, pos: Pos) -> Word:
        return self.words(pos[0])[pos[1]]

    def word_at(self, pno, x, y) -> int | None:
        """Index of the word on a page nearest the point (x, y); None if the page has no text."""
        words = self.words(pno)
        if not words:
            return None

        def dist(w):
            dx, dy = max(w[0] - x, x - w[2], 0), max(w[1] - y, y - w[3], 0)
            return dx * dx + 9 * dy * dy  # rather the same line than the nearest box

        return min(range(len(words)), key=lambda k: dist(words[k]))

    # ------------------------------------------------------------ words
    def edge(self, pno, d) -> Pos | None:
        """First word of the first page with text from pno on (d=1), or the last word of the
        last page with text up to pno (d=-1)."""
        for k in range(SKIP_PAGES + 1):
            p = pno + k * d
            if not 0 <= p < self.n:
                return None
            n = len(self.words(p))
            if n:
                return (p, 0) if d > 0 else (p, n - 1)
        return None

    def step(self, pos: Pos, d) -> Pos | None:
        """The next (d=1) or previous (d=-1) word, on another page if need be."""
        p, i = pos
        if 0 <= i + d < len(self.words(p)):
            return (p, i + d)
        return self.edge(p + d, d)

    # ------------------------------------------------------------ rows
    def want(self, pos: Pos) -> float:
        """How far right of its column's left edge a word sits: what j / k try to keep."""
        words, rows, row_of = self.page(pos[0])
        w = words[pos[1]]
        return (w[0] + w[2]) / 2 - rows[row_of[pos[1]]][2]

    def row_step(self, pos: Pos, d, want) -> Pos | None:
        """The word nearest `want` on the row below (d=1) or above (d=-1)."""
        p, i = pos
        words, rows, row_of = self.page(p)
        r = row_of[i] + d
        if not 0 <= r < len(rows):
            e = self.edge(p + d, d)
            if e is None:
                return None
            p = e[0]
            words, rows, _ = self.page(p)
            r = 0 if d > 0 else len(rows) - 1
        a, b, x0 = rows[r]
        x = x0 + want
        return p, min(range(a, b), key=lambda k: max(words[k][0] - x, x - words[k][2], 0))

    def row_edge(self, pos: Pos, end) -> Pos:
        """First (or, with end, last) word of the row pos is on."""
        _, rows, row_of = self.page(pos[0])
        a, b, _ = rows[row_of[pos[1]]]
        return (pos[0], b - 1 if end else a)

    # ------------------------------------------------------------ sentences
    def ends_sentence(self, pos: Pos) -> bool:
        w = self.word(pos)[4]
        if not END_RE.search(w):
            return False
        core = w.rstrip(CLOSERS).lstrip(OPENERS)
        if core.lower() in ABBREV or INITIAL_RE.match(core):
            return False
        nxt = self.step(pos, 1)
        if nxt is None:
            return True
        first = next((c for c in self.word(nxt)[4] if c.isalnum()), "")
        return not first.islower()  # "e.g. the" / "approx. three" go on; "end. The" does not

    def sentence_start(self, pos: Pos) -> Pos:
        for _ in range(SENTENCE_WORDS):
            prev = self.step(pos, -1)
            if prev is None or self.ends_sentence(prev):
                break
            pos = prev
        return pos

    def sentence_end(self, pos: Pos) -> Pos:
        for _ in range(SENTENCE_WORDS):
            if self.ends_sentence(pos):
                break
            nxt = self.step(pos, 1)
            if nxt is None:
                break
            pos = nxt
        return pos

    def sentence_step(self, pos: Pos, d) -> Pos:
        """Start of the next sentence (d=1); start of this one, or of the previous one when
        already there (d=-1).  As vim's ) and (."""
        if d > 0:
            end = self.sentence_end(pos)
            return self.step(end, 1) or end
        start = self.sentence_start(pos)
        if start != pos:
            return start
        prev = self.step(pos, -1)
        return self.sentence_start(prev) if prev else pos

    # ------------------------------------------------------------ selection
    def rects(self, pno, a, b) -> list[tuple[float, float, float, float]]:
        """One box per row for the words [a, b) of a page: what a selection paints."""
        words, _, row_of = self.page(pno)
        out, row = [], None
        for k in range(a, b):
            x0, y0, x1, y1, _ = words[k]
            if out and row_of[k] == row:
                r = out[-1]
                out[-1] = (min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1))
            else:
                out.append((x0, y0, x1, y1))
                row = row_of[k]
        return out

    def text(self, lo: Pos, hi: Pos, linewise=False) -> str:
        """The words lo..hi (both included) as text (see join)."""

        def walk():
            pos = lo
            while pos is not None:
                yield pos
                if pos >= hi:
                    return
                pos = self.step(pos, 1)

        return self.join(walk(), linewise)

    def text_in(self, pno, rect) -> str:
        """The words of a page whose middle lies in rect (x0, y0, x1, y1), as running prose."""
        x0, y0, x1, y1 = rect
        words = self.words(pno)
        return self.join(
            (pno, k)
            for k, w in enumerate(words)
            if x0 <= (w[0] + w[2]) / 2 <= x1 and y0 <= (w[1] + w[3]) / 2 <= y1
        )

    def join(self, positions, linewise=False) -> str:
        """The words at positions (in reading order) as text.  Rows are joined by a space, or a
        newline when linewise, and a word hyphenated across a line break is put back together."""
        out: list[str] = []
        last_row = None
        for pos in positions:
            _, _, row_of = self.page(pos[0])
            w = self.word(pos)[4]
            row = (pos[0], row_of[pos[1]])
            if out:
                prev = out[-1]
                if row == last_row:
                    out.append(" ")
                elif linewise:
                    out.append("\n")
                elif prev.endswith("­") or (
                    len(prev) > 1 and prev.endswith("-") and w[:1].islower()
                ):
                    out[-1] = prev[:-1]  # "correc-" + "tion"
                else:
                    out.append(" ")
            out.append(w)
            last_row = row
        return "".join(out).replace("­", "")
