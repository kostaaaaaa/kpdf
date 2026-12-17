"""The spotlight: what showcase.py finds on a slide, then the keys in the real widget (offscreen)."""

import pymupdf
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from kpdf import showcase
from kpdf.viewer import Viewer


def wait_until(cond, timeout=3000, step=10):
    waited = 0
    while not cond() and waited < timeout:
        QTest.qWait(step)
        waited += step
    return cond()


@pytest.fixture(scope="module")
def slides(slides_pdf):
    doc = pymupdf.open(slides_pdf)
    body = showcase.body_family(doc, range(doc.page_count))
    yield doc, body
    doc.close()


def found(slides, i):
    doc, body = slides
    return showcase.find(doc[i], body)


# ----------------------------------------------------------------- what is found
def test_body_font_is_the_text_not_the_math(slides):
    assert slides[1] == "Helvetica"


def test_font_family_drops_subset_size_and_style():
    assert showcase._family("ABCDEF+LMSans10-Bold") == "LMSans"
    assert showcase._family("CMSS10") == "CMSS"


def test_slide_things_in_reading_order(slides):
    assert [t.kind for t in found(slides, 0)] == ["text", "equation", "figure", "text", "text"]
    assert [t.kind for t in found(slides, 1)] == ["table", "figure", "text", "text"]


def test_title_bar_and_footline_are_left_out(slides):
    for i in (0, 1):
        assert all(t.rect.y0 >= 28 and t.rect.y1 <= 260 for t in found(slides, i))


def test_wrapped_lines_stay_with_their_paragraph_or_bullet(slides):
    para, *_, second = found(slides, 0)
    assert para.rect.y1 > 60  # both lines of the paragraph
    assert second.rect.y1 > 170  # the bullet and the line it wraps onto


def test_equation_rows_are_one_equation(slides):
    eq = found(slides, 0)[1]
    assert eq.rect.y0 < 85 and eq.rect.y1 > 100


def test_figure_takes_its_label_and_caption(slides):
    fig = found(slides, 0)[2]
    assert fig.rect.contains(pymupdf.Rect(220, 120, 330, 200))
    assert fig.rect.y1 > 210  # the "Fig 1:" line under it


def test_table_is_one_thing_and_a_circuit_is_not_a_table(slides):
    table, circuit = found(slides, 1)[:2]
    assert (round(table.rect.y0), round(table.rect.y1)) == (60, 120)
    # its wires have the same ends, as a table's rules do, but gates sit on them
    assert circuit.kind == "figure"
    assert circuit.rect.x0 < 215  # the kets beside the wires belong to it


def test_bullets_drawn_as_balls_are_bullets_and_stray_marks_are_nothing(slides):
    first, second = found(slides, 1)[2:]
    assert first.rect.x0 < 33 and second.rect.x0 < 33  # each starts at its ball
    assert first.rect.y1 < second.rect.y1


def test_accent_is_the_decks_colour(slides, paper_pdf):
    doc, _ = slides
    assert showcase.accent(doc[0]) == pytest.approx((0.4, 0.4, 0.8))  # the progress bar, not pastel
    paper = pymupdf.open(paper_pdf)
    assert showcase.accent(paper[0]) is None
    paper.close()


# ----------------------------------------------------------------- the keys
@pytest.fixture
def deck(qapp, slides_pdf):
    v = Viewer(slides_pdf)
    v.show()
    QTest.keyClick(v, "p")
    qapp.processEvents()
    yield v
    v.close()


def kinds(v):
    return v.things()[v.spot].kind if v.spot is not None else None


def test_tab_lights_equations_and_figures_then_goes_out(deck):
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    assert kinds(deck) == "equation"
    assert wait_until(lambda: deck._lit == 1.0)
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    assert kinds(deck) == "figure"  # text is left out: F reaches it
    QTest.keyClick(deck, Qt.Key.Key_Tab)  # after the last one the light fades out
    assert wait_until(lambda: deck.spot is None)
    QTest.keyClick(deck, Qt.Key.Key_Backtab)  # Shift-Tab starts from the end
    assert kinds(deck) == "figure"


def test_f_labels_everything_and_a_label_lights_it(deck):
    QTest.keyClick(deck, "F")
    assert len(deck.spot_hints) == len(deck.things()) == 5
    label, j = deck.spot_hints[3]
    QTest.keyClicks(deck, label)
    assert deck.spot == j and deck.spot_hints is None


def test_f_labels_ignore_stray_letters_and_esc_hides_them(deck):
    QTest.keyClick(deck, "F")
    stray = next(c for c in "qxyz" if not any(lb.startswith(c) for lb, _ in deck.spot_hints))
    QTest.keyClick(deck, stray)
    assert deck.spot_hints is not None and deck.spot_typed == ""
    QTest.keyClick(deck, Qt.Key.Key_Escape)
    assert deck.spot_hints is None and deck.spot is None


def test_z_zooms_in_sharp_and_back_out(deck):
    QTest.keyClick(deck, "z")  # nothing lit: lights what Tab would, then zooms
    assert kinds(deck) == "equation"
    assert wait_until(lambda: deck._zoomed == 1.0)
    assert deck.spot_transform().m11() > 1.5
    deck.grab()  # paints: once zoomed in, the view on screen is rendered at its own size
    assert deck._sharp is not None
    QTest.keyClick(deck, "z")
    assert wait_until(lambda: deck._zoomed == 0.0)
    assert deck.spot is not None  # still lit, just not zoomed


def test_esc_puts_the_light_out(deck):
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    QTest.keyClick(deck, "z")
    QTest.keyClick(deck, Qt.Key.Key_Escape)
    assert wait_until(lambda: deck.spot is None)
    assert deck._zoomed == 0.0 and deck._lit == 0.0


def test_another_slide_or_leaving_puts_the_light_out_at_once(deck):
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    QTest.keyClick(deck, "j")
    assert deck.slide == 1 and deck.spot is None
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    assert kinds(deck) == "table"
    QTest.keyClick(deck, "p")
    assert not deck.presenting and deck.spot is None


def test_painting_while_lit_and_labelled(deck):
    QTest.keyClick(deck, Qt.Key.Key_Tab)
    QTest.keyClick(deck, "F")
    assert not deck.grab().isNull()


def test_tab_still_cycles_links_when_not_presenting(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    QTest.keyClick(v, Qt.Key.Key_Tab)
    assert v.sel_active and v.spot is None
    v.close()


def test_no_search_while_presenting(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    v._submit_search("QEC")
    assert v.search is not None
    QTest.keyClick(v, "p")  # presenting ends the search: its matches would mark the slides
    assert v.search is None and not v.bar.isVisible()
    QTest.keyClick(v, "f")
    assert not v.bar.isVisible()
    QTest.keyClick(v, "p")
    QTest.keyClick(v, "f")  # back to reading: search is there again
    assert v.bar.isVisible()
    v.close()
