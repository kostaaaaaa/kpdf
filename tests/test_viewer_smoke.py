"""Drive the real widget offscreen with real key events."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from kpdf.viewer import Viewer


@pytest.fixture
def viewer(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    qapp.processEvents()
    yield v
    v.close()


def test_links_are_collected_lazily(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    assert v._link_iter is not None and v._links == []  # nothing scanned before the first paint
    assert len(v.links) == 5  # first real use finishes the scan
    assert v._link_iter is None
    v.close()


def wait_until(cond, timeout=3000, step=10):
    waited = 0
    while not cond() and waited < timeout:
        QTest.qWait(step)
        waited += step
    return cond()


def test_slash_selects_link_and_shows_preview(viewer):
    QTest.keyClick(viewer, "/")
    # highlight is immediate; the preview is built a moment later unless already cached
    assert viewer.sel_active and 0 <= viewer.sel < len(viewer.links)
    assert wait_until(lambda: viewer.preview is not None)
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.preview is None


def test_cycle_forward_and_back(viewer):
    QTest.keyClick(viewer, "/")
    first = viewer.sel
    QTest.keyClick(viewer, "/")
    assert viewer.sel == (first + 1) % len(viewer.links)
    QTest.keyClick(viewer, "?")
    assert viewer.sel == first


def test_enter_follows_link_and_backspace_returns(viewer):
    QTest.keyClick(viewer, "/")
    target = viewer.links[viewer.sel].dpage
    sy_before = viewer.sy
    QTest.keyClick(viewer, Qt.Key.Key_Return)
    assert len(viewer.history) == 1
    assert viewer.current_page() == target
    QTest.keyClick(viewer, Qt.Key.Key_Backspace)
    assert viewer.history == []
    assert viewer.sy == pytest.approx(sy_before)  # back restores the exact scroll position


def test_page_jumps(viewer):
    QTest.keyClick(viewer, "B")
    assert viewer.current_page() == viewer.n - 1
    QTest.keyClick(viewer, "T")
    assert viewer.current_page() == 0
    QTest.keyClick(viewer, "J")
    assert viewer.current_page() == 1
    QTest.keyClick(viewer, "K")
    assert viewer.current_page() == 0


def test_hints_label_the_links_on_screen(viewer):
    QTest.keyClick(viewer, "F")
    on_screen = [i for i, L in enumerate(viewer.links) if viewer.link_visible(i)]
    assert len(on_screen) > 1  # page 1 has three links
    assert sorted(i for _, i in viewer.hints) == on_screen
    label, target = viewer.hints[-1]
    for c in label:
        QTest.keyClick(viewer, c)
    assert viewer.hints is None
    assert viewer.sel == target and viewer.sel_active  # selected as / would: Enter follows it
    QTest.keyClick(viewer, Qt.Key.Key_Return)
    assert viewer.current_page() == viewer.links[target].dpage


def test_hints_ignore_stray_letters_and_cancel(viewer):
    QTest.keyClick(viewer, "F")
    stray = next(c for c in "zxqyv" if not any(lb.startswith(c) for lb, _ in viewer.hints))
    QTest.keyClick(viewer, stray)
    assert viewer.hints is not None and viewer.hint_typed == ""
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.hints is None and not viewer.sel_active
    QTest.keyClick(viewer, "F")
    QTest.keyClick(viewer, "J")  # a letter: ignored, the hints stay
    assert viewer.hints is not None
    QTest.keyClick(viewer, "/")  # not a letter: the hints go and / cycles as usual
    assert viewer.hints is None and viewer.sel_active
