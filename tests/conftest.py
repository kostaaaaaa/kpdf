"""Shared fixtures. All PDFs are generated on the fly, so no paper is ever committed."""

import os
import random
import tempfile

# Must be set before Qt is imported anywhere: tests run without a display.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Leave the user's own files alone, and start every test from the same view: no resume positions
# (each closed viewer would otherwise reopen the next one where it stopped), and SyncTeX sockets in
# a private folder instead of the real $XDG_RUNTIME_DIR/kpdf.
os.environ["KPDF_STATE_DIR"] = "off"
os.environ["XDG_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="kpdf-test-run-")

import pymupdf  # noqa: E402
import pytest  # noqa: E402

WORDS = (
    "quantum error correction stabilizer syndrome decoder logical qubit threshold surface code "
    "noise channel"
).split()


def _filler(page, rng, lines=40, y0=100):
    y = y0
    for _ in range(lines):
        page.insert_text((50, y), " ".join(rng.choice(WORDS) for _ in range(10)), fontsize=9)
        y += 12


def _link(page, needle, dest_page, dest_y):
    """Make the first occurrence of `needle` on `page` a link to (dest_page, y=dest_y)."""
    rect = page.search_for(needle)[0]
    page.insert_link(
        {
            "kind": pymupdf.LINK_GOTO,
            "from": rect,
            "page": dest_page,
            "to": pymupdf.Point(50, dest_y),
        }
    )


@pytest.fixture(scope="session")
def paper_pdf(tmp_path_factory) -> str:
    """A tiny 'paper': citations and a figure reference that link to pages 3 and 2."""
    rng = random.Random(7)
    doc = pymupdf.open()
    for _ in range(4):  # create every page first: adding pages invalidates earlier Page objects
        doc.new_page()

    doc[0].insert_text((50, 60), "Surface codes [1] and decoders [2] reduce noise.", fontsize=10)
    doc[0].insert_text((50, 80), "Fig. 1 shows the QEC cycle.", fontsize=10)
    _filler(doc[0], rng)
    doc[1].insert_text((50, 60), "Threshold results in [3] and again [1] later.", fontsize=10)
    _filler(doc[1], rng)

    doc[2].insert_text((50, 100), "Figure 1: The QEC cycle.", fontsize=10)
    doc[2].draw_rect(pymupdf.Rect(60, 120, 300, 260))

    doc[3].insert_text((50, 60), "References", fontsize=12)
    for i, y in enumerate((100, 115, 130), start=1):
        doc[3].insert_text((50, y), f"[{i}] A. Author, Paper number {i}, 2020.", fontsize=9)

    _link(doc[0], "[1]", 3, 100)
    _link(doc[0], "[2]", 3, 115)
    _link(doc[0], "Fig. 1", 2, 100)
    _link(doc[1], "[3]", 3, 130)
    _link(doc[1], "[1]", 3, 100)

    path = tmp_path_factory.mktemp("pdf") / "paper.pdf"
    doc.save(path)
    return str(path)


def _web_link(page, needle, uri):
    page.insert_link({"kind": pymupdf.LINK_URI, "from": page.search_for(needle)[0], "uri": uri})


@pytest.fixture(scope="session")
def web_pdf(tmp_path_factory) -> str:
    """Internal and web links side by side on page 1, a lone web link on page 2, and a file: link
    that must never be offered."""
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page()
    doc[0].insert_text(
        (50, 60), "See [1] and the code at https://example.org/qec today.", fontsize=10
    )
    doc[0].insert_text((50, 80), "Write to author@example.org or read [2].", fontsize=10)
    doc[1].insert_text((50, 400), "Data: www.example.org/data", fontsize=10)

    _link(doc[0], "[1]", 1, 100)
    _web_link(doc[0], "https://example.org/qec", "https://example.org/qec")
    _web_link(doc[0], "today.", "file:///etc/passwd")
    _web_link(doc[0], "author@example.org", "mailto:author@example.org")
    _link(doc[0], "[2]", 1, 115)
    _web_link(doc[1], "www.example.org/data", "www.example.org/data")

    path = tmp_path_factory.mktemp("pdf") / "web.pdf"
    doc.save(path)
    return str(path)


@pytest.fixture(scope="session")
def dense_pdf(tmp_path_factory) -> str:
    """Link-dense pages with arbitrary rectangles, for comparing against a brute-force scan."""
    rng = random.Random(1)
    n = 3
    doc = pymupdf.open()
    for _ in range(n):
        _filler(doc.new_page(), rng, lines=55, y0=60)
    for page in doc:
        for _ in range(30):
            x, y = 50 + rng.random() * 400, 60 + rng.random() * 600
            page.insert_link(
                {
                    "kind": pymupdf.LINK_GOTO,
                    "from": pymupdf.Rect(x, y - 9, x + 30, y + 2),
                    "page": rng.randrange(n),
                    "to": pymupdf.Point(50, 100),
                }
            )
    path = tmp_path_factory.mktemp("pdf") / "dense.pdf"
    doc.save(path)
    return str(path)


@pytest.fixture(scope="session")
def color_pdf(tmp_path_factory) -> str:
    """Page 1: a red box and a small photo (a raster image) on white.  Page 2: a scanned page,
    one page-sized light grey image."""
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page()
    doc[0].draw_rect(pymupdf.Rect(50, 50, 150, 100), color=None, fill=(0.8, 0.1, 0.1))
    photo = pymupdf.Pixmap(pymupdf.csRGB, 20, 10, bytes((40, 120, 200)) * 200, False)
    doc[0].insert_image(pymupdf.Rect(200, 50, 300, 100), pixmap=photo)
    scan = pymupdf.Pixmap(pymupdf.csRGB, 20, 20, bytes((230, 230, 230)) * 400, False)
    doc[1].insert_image(doc[1].rect, pixmap=scan, keep_proportion=False)
    path = tmp_path_factory.mktemp("pdf") / "color.pdf"
    doc.save(path)
    return str(path)


@pytest.fixture(scope="session")
def slides_pdf(tmp_path_factory) -> str:
    """Two beamer-sized slides for the spotlight.  1: a title bar with a progress bar, then a
    paragraph, a two-row equation (Symbol is its 'math font'), a figure with a label and a caption,
    and two bullets, the second wrapping.  2: a booktabs-style table, a circuit (wires, a gate, a
    control, kets beside it), two bullets drawn as balls, navigation marks, and a footline of three
    boxes."""
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page(width=363, height=272)
    white, line = {"color": None, "fill": (1, 1, 1)}, {"color": (0, 0, 0), "width": 0.4}
    s = doc[0]
    s.draw_rect(s.rect, **white)
    s.draw_rect(pymupdf.Rect(0, 0, 363, 28), color=None, fill=(0.8, 0.8, 1.0))
    s.draw_rect(pymupdf.Rect(0, 0, 200, 3), color=None, fill=(0.4, 0.4, 0.8))
    s.insert_text((10, 20), "Master equation", fontsize=14)
    s.insert_text((28, 50), "To describe the evolution we use", fontsize=10)
    s.insert_text((28, 62), "the time-local master equation.", fontsize=10)
    s.insert_text((80, 90), "r(t) = K r(t)", fontname="symb", fontsize=11)
    s.insert_text((80, 104), "K r = -i[H, r]", fontname="symb", fontsize=11)
    s.draw_rect(pymupdf.Rect(220, 120, 330, 200), **line)
    s.insert_text((268, 165), "A", fontsize=20)
    s.insert_text((220, 212), "Fig 1: A schematic.", fontsize=8)
    s.insert_text((30, 140), "• First point", fontsize=10)
    s.insert_text((30, 160), "• Second point that wraps", fontsize=10)
    s.insert_text((40, 172), "onto a second line", fontsize=10)

    s = doc[1]
    s.draw_rect(s.rect, **white)
    for x0, shade in ((0, 0.7), (121, 0.8), (242, 0.9)):
        s.draw_rect(pymupdf.Rect(x0, 260, x0 + 121, 272), color=None, fill=(0.2, 0.2, shade))
    s.insert_text((10, 269), "Author", fontsize=7)
    for y in (60, 80, 120, 120):  # the last rule twice: one rule all the same
        s.draw_line((30, y), (200, y), **line)
    s.insert_text((35, 74), "Code d p", fontsize=9)
    s.insert_text((35, 94), "Repetition 3 0.5", fontsize=9)
    s.insert_text((35, 108), "Surface 5 0.01", fontsize=9)
    for y in (70, 100):
        s.draw_line((230, y), (340, y), **line)
    s.draw_rect(pymupdf.Rect(270, 62, 290, 78), **line)
    s.insert_text((276, 74), "H", fontsize=9)
    s.draw_line((250, 70), (250, 100), **line)
    s.draw_circle((250, 70), 2, color=None, fill=(0, 0, 0))
    s.insert_text((212, 73), "|0>", fontsize=9)
    s.insert_text((212, 103), "|1>", fontsize=9)
    for y in (150, 162):
        s.draw_circle((34, y), 2.5, color=None, fill=(0.2, 0.2, 0.7))
        s.insert_text((40, y + 3), f"Ball bullet at {y}", fontsize=9)
    for x in (300, 310):
        s.draw_rect(pymupdf.Rect(x, 245, x + 6, 250), color=None, fill=(0.5, 0.5, 0.5))
    path = tmp_path_factory.mktemp("pdf") / "slides.pdf"
    doc.save(path)
    return str(path)


@pytest.fixture(scope="session")
def qapp():
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])
