"""The word cursor (v): reading order, motions and yanked text, then the real widget by keys."""

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from kpdf.cursor import PageText, reading_order
from kpdf.viewer import Viewer, read_pdf

W = 600  # page width of the synthetic pages


def line(text, x, y, block, h=10.0):
    """page.get_text("words") tuples for one line of text starting at (x, y)."""
    out = []
    for i, word in enumerate(text.split()):
        w = 6.0 * len(word)
        out.append((x, y, x + w, y + h, word, block, 0, i))
        x += w + 4
    return out


def texts(words):
    return [w[4] for w in words]


# ----------------------------------------------------------------- reading order
def two_column_page():
    body = "alpha beta gamma delta epsilon zeta eta theta"  # 8 words: a 'long' line (> W / 4)
    raw = line("Journal of Things page 7", 220, 780, 0)  # footer, first in the content stream
    raw += line("3", 560, 20, 1)  # running header at the top right
    for i in range(6):  # right column before the left one, as some producers write it
        raw += line(f"R{i} {body}", 320, 100 + 14 * i, 10 + i)
    for i in range(6):
        raw += line(f"L{i} {body}", 40, 100 + 14 * i, 20 + i)
    return raw


def test_two_columns_read_left_then_right_with_header_first_and_footer_last():
    words, rows = reading_order(two_column_page(), W)
    starts = [words[a][4] for a, _, _ in rows]
    assert starts == ["3", *(f"L{i}" for i in range(6)), *(f"R{i}" for i in range(6)), "Journal"]


def test_abstract_across_both_columns_comes_first_and_columns_stay_apart():
    raw = []
    for i in range(8):  # a full-width abstract: more than a third of the long lines
        raw += line(f"A{i} " + "wide " * 14, 40, 8 + 11 * i, i)  # above the columns
    raw += two_column_page()[6:]  # the columns, without footer and header
    words, rows = reading_order(raw, W)
    starts = [words[a][4] for a, _, _ in rows]
    assert starts[:8] == [f"A{i}" for i in range(8)]
    assert starts[8:] == [*(f"L{i}" for i in range(6)), *(f"R{i}" for i in range(6))]


def test_one_column_page_is_read_top_to_bottom():
    raw = line("first line of the page here", 40, 100, 0)
    raw += line("short", 400, 114, 1)  # a short line in the right half: not a column
    raw += line("third line of the page here", 40, 128, 2)
    words, _ = reading_order(raw, W)
    assert texts(words)[:6] == ["first", "line", "of", "the", "page", "here"]
    assert texts(words)[6] == "short"


def test_lines_on_one_baseline_make_one_row_in_x_order():
    raw = line("(3)", 500, 100, 0) + line("E = mc2", 200, 100, 1)  # equation number first
    words, rows = reading_order(raw, W)
    assert len(rows) == 1
    assert texts(words) == ["E", "=", "mc2", "(3)"]


def test_rotated_margin_stamp_is_skipped():
    stamp = [
        (11, 412, 38, 578, "arXiv:2412.01998v2", 0, 0, 0),
        (11, 318, 38, 402, "[quant-ph]", 0, 0, 1),
    ]
    words, _ = reading_order(stamp + line("body text", 60, 400, 1), W)
    assert texts(words) == ["body", "text"]


# ------------------------------------------------------------ motions and text
class FakeDoc(list):
    """Enough of a pymupdf Document for PageText: pages that return prepared words."""

    @property
    def page_count(self):
        return len(self)


def fake_doc(*pages):
    """Each page is a list of text lines, set one below the other in a single column."""
    doc = FakeDoc()
    for page in pages:
        raw = [w for i, text in enumerate(page) for w in line(text, 40, 100 + 14 * i, i)]
        doc.append(
            SimpleNamespace(rect=SimpleNamespace(width=W), get_text=lambda *_, r=raw, **__: r)
        )
    return doc


def word_of(pt, pos):
    return pt.word(pos)[4]


def test_sentences_skip_abbreviations_and_initials():
    pt = PageText(
        fake_doc(["We use codes, e.g. the surface code by A. Kitaev.", "Fig. 2 shows it."]), 0
    )
    start = (0, 0)
    end = pt.sentence_end(start)
    assert word_of(pt, end) == "Kitaev."
    nxt = pt.sentence_step(start, 1)
    assert word_of(pt, nxt) == "Fig."
    assert pt.sentence_start(pt.step(nxt, 1)) == nxt  # from "2" back to "Fig."
    assert pt.sentence_step(nxt, -1) == start  # at a sentence start: the previous one


def test_motions_cross_pages_and_skip_pages_without_text():
    pt = PageText(fake_doc(["one two"], [], ["three four"]), 0)
    assert pt.step((0, 1), 1) == (2, 0)
    assert pt.step((2, 0), -1) == (0, 1)
    assert pt.step((2, 1), 1) is None
    assert pt.row_step((0, 0), 1, pt.want((0, 0))) == (2, 0)


def test_j_and_k_keep_the_column_position():
    pt = PageText(fake_doc(["aa bb cc dd", "a", "aa bb cc dd"]), 0)
    start = (0, 2)  # "cc"
    want = pt.want(start)
    mid = pt.row_step(start, 1, want)
    assert word_of(pt, mid) == "a"  # a short line: the nearest word
    assert word_of(pt, pt.row_step(mid, 1, want)) == "cc"  # and back to the same place


def test_yanked_text_joins_hyphenated_words_and_lines():
    pt = PageText(fake_doc(["error correc-", "tion is moti­", "vated by space-", "Time"]), 0)
    lo, hi = (0, 0), (0, 8)
    assert pt.text(lo, hi) == "error correction is motivated by space- Time"
    assert pt.text(lo, hi, linewise=True) == "error correc-\ntion is moti\nvated by space-\nTime"


def test_selection_rects_are_one_box_per_line():
    pt = PageText(fake_doc(["one two three", "four five"]), 0)
    boxes = pt.rects(0, 1, 4)  # "two three" + "four"
    assert len(boxes) == 2
    assert boxes[0][0] == pt.words(0)[1][0] and boxes[0][2] == pt.words(0)[2][2]


# ------------------------------------------------------------------ the widget
@pytest.fixture
def viewer(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    qapp.processEvents()
    QTest.keyClick(v, "T")  # whatever position was remembered: start at the top
    yield v
    v.close()


def keys(v, seq):
    for ch in seq:
        QTest.keyClick(v, ch)


def cur(v):
    return v.page_text.word(v.cursor)[4]


SENTENCE = "Surface codes [1] and decoders [2] reduce noise."


def test_v_shows_the_cursor_on_the_first_word_and_esc_hides_it(viewer):
    keys(viewer, "v")
    assert viewer.cursor == (0, 0) and cur(viewer) == "Surface"
    keys(viewer, "ww")
    assert cur(viewer) == "[1]"
    keys(viewer, "$")
    assert cur(viewer) == "noise."
    keys(viewer, "0")
    assert cur(viewer) == "Surface"
    keys(viewer, ")")
    assert cur(viewer) == "Fig."
    keys(viewer, "k")
    assert cur(viewer) == "Surface"
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.cursor is None


def test_visual_selection_is_yanked_to_the_clipboard(viewer):
    keys(viewer, "vvee")
    assert viewer.selection() == ((0, 0), (0, 2))
    keys(viewer, "y")
    assert QApplication.clipboard().text() == "Surface codes [1]"
    assert viewer.anchor is None and viewer.cursor == (0, 0)  # back to the start, as in vim
    assert viewer.flash == "yanked 3 words"


def test_is_selects_the_sentence_and_o_swaps_the_ends(viewer):
    keys(viewer, "vwwwvis")
    assert viewer.selection() == ((0, 0), (0, 7))
    keys(viewer, "o")
    assert viewer.cursor == (0, 0) and viewer.anchor == (0, 7)
    keys(viewer, "y")
    assert QApplication.clipboard().text() == SENTENCE


def test_V_selects_whole_lines(viewer):
    keys(viewer, "Vj")
    assert viewer.cursor is not None and viewer.linewise
    keys(viewer, "y")
    assert QApplication.clipboard().text() == SENTENCE + "\nFig. 1 shows the QEC cycle."
    assert viewer.flash == "yanked 2 lines"


def test_esc_ends_the_selection_before_hiding_the_cursor(viewer):
    keys(viewer, "vvl")
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.anchor is None and viewer.cursor is not None
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.cursor is None


def test_cursor_starts_on_the_search_match_and_n_carries_it(viewer):
    viewer._submit_search("QEC")
    keys(viewer, "v")
    assert viewer.cursor == (0, 12) and cur(viewer) == "QEC"
    keys(viewer, "n")
    assert viewer.cursor[0] == 2 and cur(viewer) == "QEC"
    viewer.close_search()


def test_cursor_follows_the_view_when_scrolling(viewer):
    keys(viewer, "v")
    for _ in range(3):
        QTest.keyClick(viewer, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
    assert viewer._on_screen(viewer.cursor[0], viewer.page_text.word(viewer.cursor))
    assert viewer.cursor != (0, 0)


def test_cursor_stays_put_across_a_reload(viewer, paper_pdf):
    keys(viewer, "vwwww")
    viewer.reload_document(read_pdf(paper_pdf))
    assert viewer.cursor == (0, 4) and cur(viewer) == "decoders"
