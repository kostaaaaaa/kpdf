"""What a link's preview shows: the citation, equation, figure or section it points at.

Heuristics over the destination page's text lines and graphics.  No Qt in here; one Previews per
document holds what it has learnt about the pages, so a reloaded PDF simply gets a new one.
"""

import contextlib
import re

import pymupdf as fitz

EQ_ABOVE, EQ_BELOW = 16, 54  # pt shown above/below an equation anchor
GENERIC_ABOVE, GENERIC_BELOW = 10, 130
FLOAT_MAX_H = 600  # pt, cap on figure/table previews

LABEL_RE = re.compile(r"^\s*(\[\d+[\d,\s\-–]*\]|\(\d+\)|\d{1,3}\.\s)")
# the label a reference list entry starts with: [12] [Smi20] (3) 12.
ENTRY_LABEL_RE = re.compile(r"^\s*(\[[^\]\s]{1,12}\]|\(\d{1,3}\)|\d{1,3}\.)\s+")
CAP_RE = re.compile(r"^\s*(fig(ure)?|table|tab|algorithm|alg|scheme)\b\.?\s*[\dIVXLCS]", re.I)
EQNUM_RE = re.compile(r"\(\s*[A-Z]?\d+(\.\d+)*[a-z]?\s*\)\s*$")
TAG_RE = re.compile(r"^\s*\(\s*[A-Z]?\d+(\.\d+)*[a-z]?\s*\)\s*$")  # a lone "(3)"
TAG_NUM_RE = re.compile(r"\(\s*([A-Z]?\d+(?:\.\d+)*[a-z]?)\s*\)\s*$")  # number inside "(3)"
LINK_NUM_RE = re.compile(r"[A-Z]?\d+(?:\.\d+)*[a-z]?")  # "(4)", "Eq. 4", "2.1."
CITE_NUM_RE = re.compile(r"^[\[\(\s]*(\d{1,3})\b")  # "[12]", "[2,", "3]."
# hyperref names its destinations by type ("cite.key", "equation.2.4", "figure.1", ...).
# When the PDF has such names they are by far the most reliable hint for what a link points at.
NAME_KINDS = (
    ("cite", re.compile(r"^(cite|bib|bibitem|ref|refs)[.:_\-@]", re.I)),
    ("eq", re.compile(r"^(equation|eqn?s?)[.:_\-]", re.I)),
    (
        "float",
        re.compile(
            r"^(figure|fig|table|tab|tbl|algorithm|alg|listing|lstlisting|scheme)[.:_\-]", re.I
        ),
    ),
    (
        "generic",
        re.compile(
            r"^(section|subsection|subsubsection|chapter|appendix|page|item|hfootnote|footnote|"
            r"theorem|lemma|proposition|definition|corollary|remark)([.:_\-*]|\d|$)",
            re.I,
        ),
    ),
)
MATH_FONT_RE = re.compile(
    r"(cmmi|cmsy|cmex|cmbsy|msam|msbm|eufm|eusm|eurm|rsfs|stmary|mtmi|mtsy|mtex|"
    r"txmi|txsy|txex|newtxmi|newtxsy|newtxex|math|symbol)",
    re.I,
)
MATH_CHARS = set(
    "\u2211\u222b\u220f\u221a\u2202\u2207\u221e\u2264\u2265\u2248\u2260\u00b1\u00d7"
    "\u2297\u2295\u27e8\u27e9\u2208\u2200\u2203\u2192\u2190\u21d2"
)
REFS_RE = re.compile(
    r"^\s*(\d+\.?|[IVX]+\.?|[A-Z]\.)?\s*(references|reference list|bibliography|"
    r"literature cited|works cited)\s*:?\s*$",
    re.I,
)
REFS_ANY_RE = re.compile(REFS_RE.pattern, re.I | re.M)  # a heading anywhere in a page's text


# get_text("dict") flags without TEXT_PRESERVE_IMAGES: image bytes would be copied for nothing
TEXT_FLAGS = fitz.TEXTFLAGS_TEXT


def _union(a, b):
    """Rect union that (unlike Rect | Rect) keeps zero-height rects."""
    return fitz.Rect(min(a.x0, b.x0), min(a.y0, b.y0), max(a.x1, b.x1), max(a.y1, b.y1))


def _median(xs):
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def name_kind(name):
    for kind, rx in NAME_KINDS:
        if rx.match(name or ""):
            return kind
    return None


class Previews:
    def __init__(self, doc):
        self.doc = doc
        self.n = doc.page_count
        self._lines = {}  # page -> [(Rect, text)]
        self._mathflag = {}  # page -> [line set in a math font / with math symbols]
        self._cols = {}  # page -> text columns
        self._gfx = {}  # page -> boxes of its images and drawings
        self._refs = False  # (page, y, x) of the References heading; None: there is none
        self._refs_next = self.n - 1  # pages are searched from the end
        self._two = None  # most pages have two columns

    def lines_of(self, pno):
        """[(Rect, text)] for every text line on a page (cached)."""
        if pno not in self._lines:
            out, flags = [], []
            for b in self.doc[pno].get_text("dict", flags=TEXT_FLAGS)["blocks"]:
                if b.get("type") != 0:
                    continue
                for ln in b["lines"]:
                    t = "".join(s["text"] for s in ln["spans"]).strip()
                    if t:
                        out.append((fitz.Rect(ln["bbox"]), t))
                        flags.append(
                            any(MATH_FONT_RE.search(s.get("font", "")) for s in ln["spans"])
                            or any(
                                c in MATH_CHARS
                                or "\u0370" <= c <= "\u03ff"
                                or "\uf000" <= c <= "\uf8ff"
                                for c in t
                            )
                        )
            self._lines[pno] = out
            self._mathflag[pno] = flags
        return self._lines[pno]

    def refs_step(self):
        """Search one more page for the last 'References' heading; False once it is found or
        every page is done.  Pages are read in plain text, ~4x cheaper than lines_of(), which
        only a page with a heading gets."""
        if self._refs is not False:
            return False
        pno = self._refs_next
        if pno < 0:
            self._refs = None
            return False
        self._refs_next -= 1
        if REFS_ANY_RE.search(self.doc[pno].get_text(flags=TEXT_FLAGS)):
            hits = [(r.y0, r.x0) for r, t in self.lines_of(pno) if REFS_RE.match(t)]
            if hits:
                self._refs = (pno, *max(hits))
        return self._refs is False

    def refs_start(self):
        """(page, y, x) of the last 'References' heading in the document, or None."""
        while self.refs_step():
            pass
        return self._refs

    def in_refs(self, pno, x, y):
        """True if (x, y) on page pno lies after the 'References' heading (column-aware)."""
        refs = self.refs_start()
        if not refs:
            return False
        if pno != refs[0]:
            return pno > refs[0]
        c, cr = self.column(pno, x), self.column(pno, refs[2])
        if c == cr:
            return y >= refs[1] - 2
        return c[0] > cr[0]  # a later column on the same page

    def _page_layout(self, pno):
        """'two' / 'one' / None (too little text to tell).

        A two-column page has long lines on both sides of the gutter and (almost) none crossing it;
        a one-column page has body lines that all cross the middle.  Counting *short* fragments
        instead (as math-heavy one-column pages are full of them) gives false positives."""
        W = self.doc[pno].rect.width
        long_ = [r for r, _ in self.lines_of(pno) if r.width >= 0.25 * W]
        if len(long_) < 10:
            return None
        left = [r for r in long_ if r.x1 <= 0.55 * W]
        right = [r for r in long_ if r.x0 >= 0.45 * W]
        cross = len(long_) - len(left) - len(right)
        return "two" if len(left) >= 5 and len(right) >= 5 and cross < 0.3 * len(long_) else "one"

    def _doc_two_column(self):
        if self._two is None:
            votes = [self._page_layout(p) for p in range(0, self.n, max(1, self.n // 12))]
            votes = [v for v in votes if v]
            self._two = votes.count("two") * 2 > len(votes)
        return self._two

    def columns(self, pno):
        """[(x0, x1), ...] text columns of a page (two for two-column papers), cached.

        Edges are percentiles over the *long* lines only, so a centred page number, a title or a
        short heading cannot drag a column edge across the gutter."""
        if pno not in self._cols:
            W = self.doc[pno].rect.width
            rs = [r for r, _ in self.lines_of(pno)]
            cols = [(0.0, W)]

            def edges(grp):
                long_ = [r for r in grp if r.width >= 0.2 * W] or grp
                xs0 = sorted(r.x0 for r in long_)
                xs1 = sorted(r.x1 for r in long_)
                return xs0[int(0.1 * (len(xs0) - 1))], xs1[int(round(0.9 * (len(xs1) - 1)))]

            if rs:
                layout = self._page_layout(pno) or ("two" if self._doc_two_column() else "one")
                cols = [edges(rs)]
                if layout == "two":
                    left = [r for r in rs if r.x1 <= 0.55 * W]
                    right = [r for r in rs if r.x0 >= 0.45 * W]
                    if left and right:
                        lcol, r_ = edges(left), edges(right)
                        if lcol[1] < r_[0]:
                            cols = [lcol, r_]
            self._cols[pno] = cols
        return self._cols[pno]

    def column(self, pno, x):
        """x-range of the text column containing x (handles two-column papers)."""
        cols = self.columns(pno)
        if len(cols) == 1:
            return cols[0]
        return cols[0] if x < (cols[0][1] + cols[1][0]) / 2 else cols[1]

    def near_line(self, pno, d, cx0, cx1):
        """First text line in the column whose centre lies below the anchor."""
        col = [(r, t) for r, t in self.lines_of(pno) if r.x0 >= cx0 - 4 and r.x1 <= cx1 + 4]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        for r, t in col:
            if (r.y0 + r.y1) / 2 > d.y + 1:
                return r, t
        return None, ""

    def classify(self, L, cx0, cx1):
        d, t = L.dest, L.text.lower()
        nk = name_kind(L.name)
        if nk:
            return nk
        if self.in_refs(L.dpage, d.x, d.y):
            return "cite"
        near_r, near_t = self.near_line(L.dpage, d, cx0, cx1)
        if near_r is not None and re.match(r"^\s*\[\d+\]", near_t):
            return "cite"
        if re.search(r"fig|table|tab\.|algorithm", t) or self.find_caption(L.dpage, d, 40):
            return "float"
        if re.search(r"\beqs?\b|equation|^\(\s*\d", t):
            return "eq"
        for r, tx in self.lines_of(L.dpage):
            if d.y - 6 <= r.y0 <= d.y + EQ_BELOW and r.x1 >= cx1 - 30 and EQNUM_RE.search(tx):
                return "eq"
        if re.fullmatch(r"\[[\d,\s\-–]+\]", t) or "et al" in t:
            return "cite"
        return "generic"

    def find_caption(self, pno, d, tol):
        best = None
        for r, t in self.lines_of(pno):
            if CAP_RE.match(t) and d.y - tol <= r.y0 <= d.y + max(tol, 520):
                if tol < 520 and abs(r.y0 - d.y) > tol:
                    continue
                if best is None or abs(r.y0 - d.y) < abs(best.y0 - d.y):
                    best = r
        return best

    @staticmethod
    def cite_label(L):
        """'[12]' / '[2,' / '3].' -> '12' / '2' / '3'; None for author-year links."""
        m = CITE_NUM_RE.match(L.text)
        return m.group(1) if m else None

    def cite_span(self, pno, d, cx0, cx1, label=None):
        col = [(r, t) for r, t in self.lines_of(pno) if r.x0 >= cx0 - 4 and r.x1 <= cx1 + 4]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        start = next((i for i, (r, _) in enumerate(col) if (r.y0 + r.y1) / 2 > d.y + 1), None)
        if label:
            # The anchor sits a little above its entry, but exactly where depends on the class file.
            # If the entry we landed on does not carry the number we followed, trust the number.
            lab = re.escape(label)
            pat = re.compile(rf"^\s*(?:\[{lab}\]|\({lab}\)|{lab}[.)]\s)")
            if start is None or not pat.match(col[start][1]):
                # never "correct" onto a numbered section heading: only accept entries in the reference list
                cand = [
                    i
                    for i, (r, t) in enumerate(col)
                    if pat.match(t)
                    and abs(r.y0 - d.y) < 160
                    and (self.in_refs(pno, r.x0, r.y0) or t.lstrip().startswith("["))
                ]
                if cand:
                    start = min(cand, key=lambda i: abs(col[i][0].y0 - d.y))
        if start is None:
            return d.y - 4, d.y + 70
        rows = []
        for r, t in col[start:]:
            if rows and abs(r.y0 - rows[-1]["y0"]) < 3:
                rows[-1]["r"] = _union(rows[-1]["r"], r)
                rows[-1]["t"] += " " + t
                rows[-1]["x0"] = min(rows[-1]["x0"], r.x0)
            else:
                rows.append({"y0": r.y0, "r": fitz.Rect(r), "t": t, "x0": r.x0})
            if len(rows) > 12:
                break
        first = rows[0]
        lh = max(first["r"].height, 6.0)
        hanging = len(rows) > 1 and rows[1]["x0"] > first["x0"] + 3
        end = first["r"].y1
        for i, row in enumerate(rows[1:], 1):
            if row["r"].y0 - end > 0.9 * lh:
                break
            if LABEL_RE.match(row["t"]):
                break
            if hanging and row["x0"] <= first["x0"] + 1.5:
                break
            end = row["r"].y1
            if i >= 7:
                break
        return first["r"].y0 - 3, end + 3

    def _graphics(self, pno):
        """(x0, y0, x1, y1) of every image and drawing on a page except page-sized ones (cached).
        Plain tuples: a figure page can hold ~10,000 paths, too many to make a Rect of each."""
        if pno not in self._gfx:
            page = self.doc[pno]
            W, H = page.rect.width, page.rect.height
            boxes = []
            with contextlib.suppress(Exception):
                boxes += [tuple(im["bbox"]) for im in page.get_image_info()]
            with contextlib.suppress(Exception):
                boxes += [tuple(dr["rect"]) for dr in page.get_cdrawings()]
            self._gfx[pno] = [
                b for b in boxes if not (b[2] - b[0] > 0.95 * W and b[3] - b[1] > 0.8 * H)
            ]
        return self._gfx[pno]

    def float_rect(self, pno, d):
        """Rect of the figure/table whose caption is near the anchor, or None."""
        P = self.doc[pno].rect
        cap = self.find_caption(pno, d, 40) or self.find_caption(pno, d, 520)
        if cap is None:
            return None
        lines = self.lines_of(pno)
        lh = max(cap.height, 6.0)
        region = fitz.Rect(cap)
        for r, _ in sorted(lines, key=lambda a: a[0].y0):
            if (
                r.y0 > region.y1 - 0.5
                and r.y0 - region.y1 < 0.6 * lh
                and min(r.x1, region.x1) - max(r.x0, region.x0) > 0.5 * min(r.width, region.width)
                and region.height < 12 * lh
            ):
                region = _union(region, r)
        cap_rect = fitz.Rect(region)

        # grow the caption over every graphic that overlaps it sideways and is within 40 pt
        x0, y0, x1, y1 = region
        used, changed = set(), True
        while changed:
            changed = False
            for i, (gx0, gy0, gx1, gy1) in enumerate(self._graphics(pno)):
                if i in used:
                    continue
                overlap = min(gx1, x1) - max(gx0, x0)
                if overlap < 0.2 * min(max(gx1 - gx0, 1.0), max(x1 - x0, 0)):
                    continue
                if max(gy0 - y1, y0 - gy1, 0) <= 40:
                    x0, y0, x1, y1 = min(x0, gx0), min(y0, gy0), max(x1, gx1), max(y1, gy1)
                    used.add(i)
                    changed = True
        region = fitz.Rect(x0, y0, x1, y1)

        if not used:  # nothing graphical found: guess by caption type
            first = next((t for r, t in lines if abs(r.y0 - cap.y0) < 0.5), "")
            if re.match(r"^\s*tab", first, re.I):
                region = fitz.Rect(cap_rect.x0, cap_rect.y0 - 6, cap_rect.x1, cap_rect.y1 + 160)
            else:
                region = fitz.Rect(cap_rect.x0, cap_rect.y0 - 260, cap_rect.x1, cap_rect.y1 + 6)

        region = fitz.Rect(region.x0 - 8, region.y0 - 10, region.x1 + 8, region.y1 + 6)
        if region.height > FLOAT_MAX_H:
            region.y0 = (
                region.y1 - FLOAT_MAX_H if cap.y0 > (region.y0 + region.y1) / 2 else region.y0
            )
            region.y1 = min(region.y1, region.y0 + FLOAT_MAX_H)
        region.intersect(P)
        return region

    @staticmethod
    def eq_label(L):
        """'(4)' / 'Eq. 4' / '2.1.' -> '4' / '4' / '2.1' (the number printed next to the equation)."""
        m = LINK_NUM_RE.search(L.text)
        return m.group(0) if m else None

    def eq_clip(self, L, cx0, cx1):
        """Rect of the displayed equation a link points at, or None if it cannot be found.

        Strategy: find the equation number "(N)" at the right margin that belongs to the link
        (matching the number in the link text if there is one, else the closest to the anchor),
        then grow the region up and down over neighbouring math rows until we hit a body-text
        line, a gap that is too large, or another equation's number.
        """
        lines = self.lines_of(L.dpage)
        if not lines:
            return None
        spans = [
            (cx0, cx1),
            (min(r.x0 for r, _ in lines), max(r.x1 for r, _ in lines)),
        ]  # column, then page
        for n, (x0, x1) in enumerate(spans):
            clip = self._eq_in_span(L, x0, x1, strict=bool(n))
            if clip is not None:
                return clip
        return None

    def _eq_in_span(self, L, x0, x1, strict=False):
        d, label = L.dest, self.eq_label(L)
        lines = self.lines_of(L.dpage)
        flags = self._mathflag[L.dpage]
        col = [
            (r, t, flags[i]) for i, (r, t) in enumerate(lines) if r.x0 >= x0 - 4 and r.x1 <= x1 + 4
        ]
        col.sort(key=lambda a: (a[0].y0, a[0].x0))
        if not col:
            return None
        lh = _median([r.height for r, _, _ in col])

        tags = []  # (rect, "3") for every equation number in the span
        for r, t, _ in col:
            ts = t.strip()
            if r.x1 < x1 - 40:  # equation numbers are flush right
                continue
            if TAG_RE.match(ts) or (
                EQNUM_RE.search(ts) and len(re.findall(r"[A-Za-z]{3,}", ts)) < 4
            ):
                m = TAG_NUM_RE.search(ts)
                tags.append((r, m.group(1) if m else ""))

        def dy(r):  # the anchor sits ~one baselineskip above the equation
            return abs((r.y0 + r.y1) / 2 - d.y - 12)

        if strict:  # whole-page pass (display spanning both columns)
            cand = [(r, n) for r, n in tags if label and n == label and dy(r) < 40]
        else:
            near = [(r, n) for r, n in tags if abs((r.y0 + r.y1) / 2 - d.y) < 250]
            cand = [(r, n) for r, n in near if label and n == label] or [
                (r, n) for r, n in near if -30 <= (r.y0 + r.y1) / 2 - d.y <= 150
            ]
        if not cand:
            return None
        tag = min(cand, key=lambda a: dy(a[0]))[0]

        rows = []  # [union rect, has_tag, text, has_math]
        for r, t, m in col:
            if rows and min(rows[-1][0].y1, r.y1) - max(rows[-1][0].y0, r.y0) > 0.3 * min(
                rows[-1][0].height, r.height
            ):
                rows[-1][0] = _union(rows[-1][0], r)
                rows[-1][2] += " " + t
                rows[-1][3] = rows[-1][3] or m
            else:
                rows.append([fitz.Rect(r), False, t, m])
        ti = None
        for i, row in enumerate(rows):
            for r, _ in tags:
                if row[0].y0 - 1 <= (r.y0 + r.y1) / 2 <= row[0].y1 + 1:
                    row[1] = True
            if row[0].y0 - 1 <= (tag.y0 + tag.y1) / 2 <= row[0].y1 + 1:
                ti = i
        if ti is None:
            return None

        def prose(row):
            """Running text rather than math.  TeX sets the line before a display flush with a
            much smaller gap when it is short, so spacing alone cannot be trusted."""
            if len(re.findall(r"[A-Za-z]{3,}", row[2])) >= 5:
                return True
            return not row[3] and row[0].x0 <= x0 + 2  # flush-left and no math font

        thr = 1.0 * lh
        lo = hi = ti
        while (
            lo > 0
            and rows[lo][0].y0 - rows[lo - 1][0].y1 <= thr
            and not rows[lo - 1][1]
            and not prose(rows[lo - 1])
        ):
            lo -= 1
        while (
            hi < len(rows) - 1
            and rows[hi + 1][0].y0 - rows[hi][0].y1 <= thr
            and not rows[hi + 1][1]
            and not prose(rows[hi + 1])
        ):
            hi += 1
        reg = rows[lo][0]
        for row in rows[lo + 1 : hi + 1]:
            reg = _union(reg, row[0])
        y0, y1 = max(reg.y0 - 3, tag.y0 - 150), min(reg.y1 + 3, tag.y1 + 150)
        if lo > 0:  # do not crop into the neighbouring text line
            y0 = max(y0, rows[lo - 1][0].y1 + 0.5)
        if hi < len(rows) - 1:
            y1 = min(y1, rows[hi + 1][0].y0 - 0.5)
        return fitz.Rect(min(x0, reg.x0) - 6, y0, max(x1, reg.x1) + 6, y1)

    def clip(self, L):
        """(rect on the destination page, kind: cite / eq / float / generic), cached on the link."""
        if L.clip is None:
            L.clip = self._clip(L)
        return L.clip

    def _clip(self, L):
        P = self.doc[L.dpage].rect
        d = L.dest
        cx0, cx1 = self.column(L.dpage, d.x)
        kind = self.classify(L, cx0, cx1)
        clip = None
        if kind == "cite":
            y0, y1 = self.cite_span(L.dpage, d, cx0, cx1, self.cite_label(L))
        elif kind == "eq":
            clip = self.eq_clip(L, cx0, cx1)
            y0, y1 = d.y - EQ_ABOVE, d.y + EQ_BELOW
        else:
            y0, y1 = d.y - GENERIC_ABOVE, d.y + GENERIC_BELOW
        if clip is None:
            clip = fitz.Rect(cx0 - 6, y0, cx1 + 6, y1)
        if kind == "float":
            fr = self.float_rect(L.dpage, d)
            if fr is not None and not fr.is_empty:
                clip = fr
        clip.intersect(P)
        if clip.is_empty or clip.height < 12 or clip.width < 12:
            clip = fitz.Rect(P.x0, max(d.y - 20, 0), P.x1, min(d.y + 150, P.y1))
        return clip, kind
