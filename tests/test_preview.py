"""What a preview shows, and the work done ahead of / and ? so that they never wait."""

import pymupdf
import pytest
from PyQt6.QtTest import QTest

from kpdf.links import collect_links
from kpdf.linkview import PREFETCH_MS
from kpdf.preview import Previews, name_kind
from kpdf.viewer import Viewer


@pytest.fixture
def paper(paper_pdf):
    with pymupdf.open(paper_pdf) as doc:
        yield doc, Previews(doc), {L.text: L for L in collect_links(doc)}


def test_destination_names_give_the_kind():
    assert name_kind("cite.knill05") == "cite"
    assert name_kind("equation.2.4") == "eq"
    assert name_kind("figure.3") == "float"
    assert name_kind("section.2") == "generic"
    assert name_kind("section*.3") == "generic"  # \section*: not taken for an equation nearby
    assert name_kind("Doc-Start") is None


def test_references_heading_is_found_one_page_at_a_time(paper):
    doc, pv, _ = paper
    assert pv.refs_step() is False  # on the last page: the first step finds it
    assert pv.refs_start()[0] == 3
    assert pv.in_refs(3, 60, 110) and not pv.in_refs(2, 60, 110)


def test_figure_preview_covers_the_drawing(paper):
    _, pv, links = paper
    clip, kind = pv.clip(links["Fig. 1"])
    assert kind == "float"
    assert clip.contains(pymupdf.Rect(60, 120, 300, 260))


def test_citation_preview_is_the_entry(paper):
    _, pv, links = paper
    clip, kind = pv.clip(links["[2]"])
    assert kind == "cite"
    assert clip.contains(pymupdf.Point(60, 112))  # "[2] A. Author, ..." (baseline 115)
    assert not clip.contains(pymupdf.Point(60, 97))  # not the entry before it


def test_idle_time_finishes_links_and_references(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    QTest.qWait(200)
    assert v._link_iter is None and len(v._links) == 5
    assert v.previews._refs is not False  # looked for before the first preview needs it
    v.close()


def test_next_preview_is_ready_before_the_next_press(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.show()
    qapp.processEvents()
    QTest.keyClick(v, "/")
    assert v.sel == 0
    QTest.qWait(PREFETCH_MS + 150)
    assert {key[0] for key in v._pv_cache} == {0, 1}
    QTest.keyClick(v, "/")
    assert v.sel == 1 and v.preview is not None and v.preview_kind == "cite"
    v.close()
