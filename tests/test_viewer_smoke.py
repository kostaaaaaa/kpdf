"""Drive the real widget offscreen with real key events."""

import os

import pymupdf
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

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


def test_idle_scanning_waits_for_the_first_paint(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    QTest.qWait(30)  # never shown, so never painted: the window comes first, idle work after it
    assert v._scanned == 0
    v.show()
    assert wait_until(lambda: v._link_iter is None)  # then idle time scans every page
    v.close()


def test_hotbar_is_made_on_first_use(viewer):
    assert viewer._hotbar is None  # opening a PDF does not list its folder
    QTest.keyClick(viewer, Qt.Key.Key_Backslash, Qt.KeyboardModifier.ControlModifier)
    bar = viewer._hotbar
    assert bar is not None and bar.isVisible() and bar.files
    QTest.keyClick(bar, Qt.Key.Key_Escape)
    assert not bar.isVisible()


def test_window_title_names_app_and_file(viewer, paper_pdf, web_pdf):
    assert viewer.windowTitle() == f"kpdf - {os.path.basename(paper_pdf)}"
    viewer.open_pdf(web_pdf)  # the hotbar swaps the PDF in the same window
    assert viewer.windowTitle() == f"kpdf - {os.path.basename(web_pdf)}"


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


def test_ctrl_i_goes_forward_again_until_a_new_jump(viewer):
    ctrl = Qt.KeyboardModifier.ControlModifier
    QTest.keyClick(viewer, "/")
    QTest.keyClick(viewer, Qt.Key.Key_Return)
    sy_link = viewer.sy
    QTest.keyClick(viewer, Qt.Key.Key_O, ctrl)
    sy_start = viewer.sy
    assert sy_start != pytest.approx(sy_link)
    QTest.keyClick(viewer, Qt.Key.Key_I, ctrl)
    assert viewer.sy == pytest.approx(sy_link)  # back where the link took us
    QTest.keyClick(viewer, Qt.Key.Key_I, ctrl)  # nothing further ahead: stays put
    assert viewer.sy == pytest.approx(sy_link)
    QTest.keyClick(viewer, Qt.Key.Key_Backspace)
    assert viewer.sy == pytest.approx(sy_start)
    QTest.keyClick(viewer, "B")  # a new jump forgets the way forward
    QTest.keyClick(viewer, Qt.Key.Key_I, ctrl)
    assert viewer.current_page() == viewer.n - 1


def test_forward_history_survives_presenting(viewer):
    ctrl = Qt.KeyboardModifier.ControlModifier
    QTest.keyClick(viewer, "B")
    QTest.keyClick(viewer, Qt.Key.Key_Backspace)
    QTest.keyClick(viewer, "p")
    QTest.keyClick(viewer, Qt.Key.Key_I, ctrl)  # slides keep their own trail, empty here
    assert viewer.slide == 0
    QTest.keyClick(viewer, "p")
    QTest.keyClick(viewer, Qt.Key.Key_I, ctrl)
    assert viewer.current_page() == viewer.n - 1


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
    assert sorted(i for _, _, i in viewer.hints) == on_screen
    label, _, target = viewer.hints[-1]
    for c in label:
        QTest.keyClick(viewer, c)
    assert viewer.hints is None
    assert viewer.sel == target and viewer.sel_active  # selected as / would: Enter follows it
    QTest.keyClick(viewer, Qt.Key.Key_Return)
    assert viewer.current_page() == viewer.links[target].dpage


def test_hints_ignore_stray_letters_and_cancel(viewer):
    QTest.keyClick(viewer, "F")
    stray = next(c for c in "zxqyv" if not any(lb.startswith(c) for lb, _, _ in viewer.hints))
    QTest.keyClick(viewer, stray)
    assert viewer.hints is not None and viewer.hint_typed == ""
    QTest.keyClick(viewer, Qt.Key.Key_Escape)
    assert viewer.hints is None and not viewer.sel_active
    QTest.keyClick(viewer, "F")
    QTest.keyClick(viewer, "J")  # a letter: ignored, the hints stay
    assert viewer.hints is not None
    QTest.keyClick(viewer, "/")  # not a letter: the hints go and / cycles as usual
    assert viewer.hints is None and viewer.sel_active


@pytest.fixture
def web_viewer(qapp, web_pdf):
    v = Viewer(web_pdf)
    v.show()
    qapp.processEvents()
    yield v
    v.close()


def _type_hint(v, uri):
    """F, then the label of the web link to uri."""
    QTest.keyClick(v, "F")
    label = next(lb for lb, L, i in v.hints if i is None and L.uri == uri)
    for c in label:
        QTest.keyClick(v, c)


def test_hints_label_web_links_and_enter_opens_them(web_viewer, monkeypatch):
    v = web_viewer
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u.toString()) or True)
    QTest.keyClick(v, "F")
    assert [(L.text, i) for _, L, i in v.hints] == [  # reading order, both kinds
        ("[1]", 0),
        ("https://example.org/qec", None),
        ("author@example.org", None),
        ("[2].", 1),
    ]
    QTest.keyClick(v, Qt.Key.Key_Escape)
    _type_hint(v, "https://example.org/qec")
    assert v.web_sel.uri == "https://example.org/qec" and not v.sel_active and v.preview is None
    assert not v.grab().isNull()  # paints the highlight and the address on the status line
    QTest.keyClick(v, Qt.Key.Key_Return)
    assert opened == ["https://example.org/qec"]
    assert v.web_sel is None and v.history == []  # opening it does not move the view
    assert v.flash.startswith("opening")


def test_slash_leaves_web_links_out_and_carries_on_from_one(web_viewer):
    v = web_viewer
    assert len(v.links) == 2  # [1] and [2]; the web links are not cycled through
    QTest.keyClick(v, "/")
    QTest.keyClick(v, "/")
    QTest.keyClick(v, "/")
    assert v.sel == 0
    _type_hint(v, "mailto:author@example.org")
    QTest.keyClick(v, "/")  # the next link after it: [2]
    assert v.sel == 1 and v.sel_active and v.web_sel is None
    _type_hint(v, "https://example.org/qec")
    QTest.keyClick(v, "?")  # the one before it: [1]
    assert v.sel == 0


def test_esc_drops_a_web_link_and_a_lone_one_is_picked_at_once(web_viewer):
    v = web_viewer
    _type_hint(v, "https://example.org/qec")
    QTest.keyClick(v, Qt.Key.Key_Escape)
    assert v.web_sel is None
    QTest.keyClick(v, "B")  # page 2 shows only www.example.org/data
    QTest.keyClick(v, "F")
    assert v.hints is None and v.web_sel.uri == "https://www.example.org/data"


def _select(v, text):
    """Select (as / would) the first link whose text is `text`."""
    v.select_link(next(i for i, L in enumerate(v.links) if L.text == text))


def test_y_yanks_the_reference_a_citation_points_at(viewer):
    _select(viewer, "[1]")
    QTest.keyClick(viewer, "y")
    assert QApplication.clipboard().text() == "A. Author, Paper number 1, 2020."  # no "[1]"
    assert viewer.flash.startswith("yanked A. Author")
    assert viewer.sel_active  # the preview stays: Enter still follows it


def test_y_on_a_link_that_is_not_a_citation_yanks_nothing(viewer):
    QApplication.clipboard().setText("kept")
    _select(viewer, "Fig. 1")
    QTest.keyClick(viewer, "y")
    assert QApplication.clipboard().text() == "kept"
    assert viewer.flash == "nothing to yank: no reference here"


def test_y_with_a_preview_open_yanks_it_before_the_cursor_word(viewer):
    QTest.keyClick(viewer, "v")  # the cursor starts on "Surface"
    _select(viewer, "[2]")
    QTest.keyClick(viewer, "y")
    assert QApplication.clipboard().text() == "A. Author, Paper number 2, 2020."
    QTest.keyClick(viewer, Qt.Key.Key_Escape)  # closes the preview, as y went to it first
    QTest.keyClick(viewer, "y")
    assert QApplication.clipboard().text() == "Surface"


def test_y_yanks_a_web_link_address(web_viewer):
    _type_hint(web_viewer, "https://example.org/qec")
    QTest.keyClick(web_viewer, "y")
    assert QApplication.clipboard().text() == "https://example.org/qec"
    _type_hint(web_viewer, "mailto:author@example.org")
    QTest.keyClick(web_viewer, "y")
    assert QApplication.clipboard().text() == "author@example.org"


def test_y_joins_a_wrapped_reference_into_one_line(qapp, tmp_path):
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page()
    doc[0].insert_text((50, 60), "As shown in [2] the codes work.", fontsize=10)
    refs = doc[1]
    refs.insert_text((50, 60), "References", fontsize=12)
    refs.insert_text((50, 100), "[1] A. Author, First paper, 2019.", fontsize=9)
    refs.insert_text((50, 115), "[2] B. Writer and C. Coder, Fault-tolerant correc-", fontsize=9)
    refs.insert_text((62, 126), "tion of surface codes, Phys. Rev. A, 2021.", fontsize=9)
    refs.insert_text((50, 141), "[3] D. Third, Another paper, 2022.", fontsize=9)
    rect = doc[0].search_for("[2]")[0]
    doc[0].insert_link(
        {"kind": pymupdf.LINK_GOTO, "from": rect, "page": 1, "to": pymupdf.Point(50, 115)}
    )
    path = tmp_path / "refs.pdf"
    doc.save(path)

    v = Viewer(str(path))
    v.show()
    qapp.processEvents()
    _select(v, "[2]")
    QTest.keyClick(v, "y")
    assert QApplication.clipboard().text() == (
        "B. Writer and C. Coder, Fault-tolerant correction of surface codes, Phys. Rev. A, 2021."
    )
    v.close()


def _rgb(img, x, y):
    """The colour at (x, y) in pt from the image's corner, on a HiDPI screen too."""
    d = img.devicePixelRatio()
    return img.pixelColor(round(x * d), round(y * d)).getRgb()[:3]


def test_dark_mode_keeps_hues_and_photos(qapp, color_pdf):
    v = Viewer(color_pdf)
    light = v.render(0, 1.0)
    v.invert = True
    dark = v.render(0, 1.0)
    assert _rgb(light, 20, 20) == (255, 255, 255) and max(_rgb(dark, 20, 20)) < 10  # paper
    r, g, b = _rgb(dark, 100, 75)  # the red box stays red (a plain negative turns it cyan)
    assert r > g + 60 and r > b + 60 and r > _rgb(light, 100, 75)[0]
    assert _rgb(dark, 250, 75) == _rgb(light, 250, 75)  # the photo is left as it was
    clip = pymupdf.Rect(150, 40, 320, 110)  # a preview's clip, cutting through the photo
    assert _rgb(v.render(0, 1.0, clip), 100, 35) == _rgb(light, 250, 75)
    assert sum(_rgb(v.render(1, 1.0), 300, 400)) < 100  # a scanned page is darkened like text
    v.close()


def test_i_toggles_dark_mode_and_redoes_the_preview(viewer):
    QTest.keyClick(viewer, "/")
    assert wait_until(lambda: viewer.preview is not None)
    shown = viewer.preview[0]
    QTest.keyClick(viewer, "i")
    assert viewer.invert and viewer.preview[0] is not shown
    assert not viewer.grab().isNull()  # paints the darkened pages and preview
    QTest.keyClick(viewer, "i")
    assert not viewer.invert


def _open(qapp, path):
    v = Viewer(path)
    v.show()
    qapp.processEvents()
    return v


def test_dark_mode_is_remembered_for_the_next_kpdf(qapp, paper_pdf, web_pdf, tmp_path, monkeypatch):
    monkeypatch.setenv("KPDF_STATE_DIR", str(tmp_path))
    v = _open(qapp, paper_pdf)
    assert not v.invert
    QTest.keyClick(v, "i")
    v.close()
    assert (tmp_path / "dark").exists()

    v = _open(qapp, web_pdf)  # one setting for every PDF
    assert v.invert
    v.open_pdf(paper_pdf)  # the hotbar keeps it too
    assert v.invert
    QTest.keyClick(v, "i")
    v.close()

    v = _open(qapp, paper_pdf)
    assert not v.invert and not (tmp_path / "dark").exists()
    v.close()


def test_dark_mode_is_not_stored_when_remembering_is_off(viewer, tmp_path, monkeypatch):
    assert os.environ["KPDF_STATE_DIR"] == "off"  # set by conftest
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))  # where it would go otherwise
    QTest.keyClick(viewer, "i")
    assert viewer.invert and list(tmp_path.iterdir()) == []
