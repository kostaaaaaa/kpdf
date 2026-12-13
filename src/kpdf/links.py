"""A PDF's links in reading order: internal ones (citations, figures, equations, sections) and
web links (DOIs, arXiv, URLs)."""

import bisect
import math

import pymupdf as fitz


class Link:
    __slots__ = ("page", "rect", "dpage", "dest", "text", "name", "uri", "order", "clip")

    def __init__(self, page, rect, dpage, dest, text, name="", uri=""):
        self.page = page  # page the link is on
        self.rect = rect  # its area there (pt, top-left origin)
        self.dpage = dpage  # destination page (-1 for a web link)
        self.dest = dest  # destination point on dpage, top-left origin
        self.text = text  # the words under the link: "[12]", "Fig. 3", ...
        self.name = name  # named destination, e.g. "cite.gottesman97" (may be empty)
        self.uri = uri  # a web link's address, see web_address; empty for an internal link
        self.order = 0  # its place among the links of its page, in reading order
        self.clip = None  # (rect, kind) of its preview, filled in by Previews.clip


WEB_SCHEMES = ("http://", "https://", "mailto:")


def web_address(uri):
    """What a link out of the PDF points at, if it is a web page or an e-mail address, else "".
    file:, javascript: and the like are never opened.  A bare "www." address gets https://."""
    u = (uri or "").strip()
    if u[:4].lower() == "www.":
        u = "https://" + u
    return u if u.lower().startswith(WEB_SCHEMES) else ""


def finite(*vals):
    return all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) < 1e7 for v in vals)


def named_point(tm, info):
    """Destination point of a resolve_names() entry (or a 'to' in that space) in page space.

    Named destinations are in raw PDF space (origin bottom-left, y up), unlike the 'to' of a direct
    GoTo link, which MuPDF already gives top-left.  `tm` is the page's transformation_matrix."""
    to = info.get("to")
    if to is None:  # e.g. {"dest": "/FitH 700"} or "/Fit"
        toks = (info.get("dest") or "").split()
        vals = []
        for tk in toks[1:]:
            try:
                vals.append(float(tk))
            except ValueError:
                vals.append(None)  # "null"
        kind = toks[0] if toks else ""
        if kind == "/XYZ" and len(vals) >= 2:
            to = (vals[0], vals[1])
        elif kind in ("/FitH", "/FitBH") and vals:
            to = (None, vals[0])
        elif kind == "/FitR" and len(vals) >= 4:
            to = (vals[0], vals[3])
        else:
            return fitz.Point(0, 0)  # /Fit, /FitV, ...: top of the page
    x, y = to[0], to[1]
    if y is None or not finite(y):
        return fitz.Point(0, 0)
    x = x if (x is not None and finite(x)) else 0.0
    return fitz.Point(x, y) * tm


def iter_page_links(doc):
    """The links of each page in turn, internal and web ones together, in reading order
    (content-stream order of the words under them, which is reading order for LaTeX)."""
    names = None
    tms = {}

    def tm_of(p):
        if p not in tms:
            tms[p] = doc[p].transformation_matrix
        return tms[p]

    for pno in range(doc.page_count):
        page = doc[pno]
        raw = page.get_links()
        if not raw:
            yield []
            continue
        words = page.get_text("words")
        # word centres sorted by y: each link only looks at the words on its own lines
        byy = sorted(((w[1] + w[3]) / 2, i, (w[0] + w[2]) / 2) for i, w in enumerate(words))
        ys = [a[0] for a in byy]
        found = []
        for lk in raw:
            dpage, pt, nm, uri = -1, None, "", ""
            kind = lk.get("kind")
            if kind == fitz.LINK_GOTO:
                dpage, to = lk.get("page", -1), lk.get("to")
                if to is not None and finite(to[0], to[1]):
                    pt = fitz.Point(to)
            elif kind == fitz.LINK_NAMED:
                nm = lk.get("nameddest") or lk.get("name") or ""
                info = None
                try:
                    if names is None:
                        names = doc.resolve_names()
                    info = names.get(nm) if nm else None
                except Exception:
                    names = names if names is not None else {}
                if info:
                    dpage = info.get("page", -1)
                    if dpage is not None and 0 <= dpage < doc.page_count:
                        pt = named_point(tm_of(dpage), info)
                elif lk.get("page") is not None and lk.get("to") is not None:
                    dpage = lk["page"]  # resolved by PyMuPDF itself, still in raw PDF space
                    if 0 <= dpage < doc.page_count:
                        pt = named_point(tm_of(dpage), {"to": tuple(lk["to"])})
            elif kind in (fitz.LINK_URI, fitz.LINK_LAUNCH):
                # MuPDF calls a /URI with no scheme ("www.x.org") a file to launch; web_address
                # keeps it and turns every other launch away
                uri = web_address(lk.get("uri") or lk.get("file"))
            if not uri and (dpage is None or not 0 <= dpage < doc.page_count):
                continue
            r = fitz.Rect(lk["from"])
            if r.width < 1 or r.height < 1:
                continue
            lo, hi = bisect.bisect_left(ys, r.y0), bisect.bisect_right(ys, r.y1)
            idx = sorted(i for _, i, cx in byy[lo:hi] if r.x0 <= cx <= r.x1)
            key = idx[0] if idx else 10**6 + int(r.y0 * 10)
            text = " ".join(words[i][4] for i in idx)
            found.append((key, r.x0, Link(pno, r, dpage, pt or fitz.Point(0, 0), text, nm, uri)))
        found.sort(key=lambda a: (a[0], a[1]))
        for n, a in enumerate(found):
            a[2].order = n
        yield [a[2] for a in found]


def collect_links(doc):
    return [lk for page_links in iter_page_links(doc) for lk in page_links]


HINT_KEYS = "sadfjklewcmpgh"  # the letters link hints (F) are made of: home row first, as in Vimium


def hint_labels(n, keys=HINT_KEYS):
    """n distinct labels, short, none of them the start of another: a label is complete the moment
    its last letter is typed.  Single letters until they run out; then a letter is given up to
    start two-letter labels, and so on (Vimium's scheme)."""
    labels, used = [""], 0
    while len(labels) - used < n or len(labels) == 1:
        prefix = labels[used]
        used += 1
        labels.extend(prefix + c for c in keys)
    return labels[used : used + n]
