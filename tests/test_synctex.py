"""SyncTeX: output parsing, the editor command, the per-PDF socket, and the viewer's two directions.

Most tests feed canned synctex output; the last one compiles a real document and is skipped when
pdflatex or synctex is not installed (as on CI)."""

import os
import shutil
import socket
import subprocess
import sys
import time

import pytest
from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtTest import QTest

from kpdf import synctex
from kpdf.viewer import Viewer

# real `synctex view` output (pdflatex, twocolumn article): one source line, two visual lines
VIEW_OUT = """This is SyncTeX command line utility, version 1.5
SyncTeX result begin
Output:/papers/main.pdf
Page:1
x:110.494576
y:313.974609
h:71.999985
v:315.911774
W:228.642578
H:8.855677
before:
offset:-1
middle:
after:
Output:/papers/main.pdf
Page:1
x:251.961502
y:302.019440
h:71.999985
v:303.956604
W:228.642578
H:8.855677
before:
offset:-1
middle:
after:
SyncTeX result end
"""

EDIT_OUT = """This is SyncTeX command line utility, version 1.5
SyncTeX result begin
Output:/papers/main.pdf
Input:/papers/./chap.tex
Line:12
Column:-1
Offset:0
Context:
SyncTeX result end
"""


def wait_until(cond, timeout=3000, step=10):
    waited = 0
    while not cond() and waited < timeout:
        QTest.qWait(step)
        waited += step
    return cond()


# ------------------------------------------------------------------ parsing
def test_parse_spec():
    assert synctex.parse_spec("12:3:/a/b.tex") == (12, 3, "/a/b.tex")
    assert synctex.parse_spec("7:0:/odd:dir/x.tex") == (7, 0, "/odd:dir/x.tex")
    assert synctex.parse_spec("7:-1:x.tex") == (7, 0, "x.tex")
    for bad in ("", "12", "12:3", "x:3:a.tex", "0:0:a.tex", "5:0:  "):
        with pytest.raises(ValueError):
            synctex.parse_spec(bad)


def test_parse_view_gives_boxes_in_page_space():
    boxes = synctex.parse_view(VIEW_OUT)
    assert [p for p, _ in boxes] == [0, 0]
    x0, y0, x1, y1 = boxes[0][1]
    assert x0 == pytest.approx(72.0, abs=0.01) and x1 == pytest.approx(300.64, abs=0.01)
    assert y1 == pytest.approx(315.91, abs=0.01)  # v is the bottom (baseline + depth)
    assert y0 == pytest.approx(315.91 - 8.86, abs=0.01)


def test_parse_view_ignores_noise():
    assert synctex.parse_view("") == []
    assert synctex.parse_view("SyncTeX result begin\nOutput:x\nPage:oops\nSyncTeX result end") == []


def test_parse_edit():
    src = synctex.parse_edit(EDIT_OUT)
    assert src == synctex.Source("/papers/chap.tex", 12, -1)
    rel = EDIT_OUT.replace("Input:/papers/./chap.tex", "Input:./chap.tex")
    assert synctex.parse_edit(rel, "/papers").input == "/papers/chap.tex"
    assert synctex.parse_edit("garbage") is None


def test_editor_argv_default_is_vimtex(monkeypatch):
    monkeypatch.delenv("KPDF_SYNCTEX_EDITOR", raising=False)
    argv = synctex.editor_argv(synctex.Source("/my papers/a.tex", 42, -1))
    assert argv == ["nvim", "--headless", "-c", "VimtexInverseSearch 42 '/my papers/a.tex'"]


def test_editor_argv_custom_template():
    src = synctex.Source("/my papers/a.tex", 42, 3)
    argv = synctex.editor_argv(src, "code --goto %{input}:%{line}:%{column}")
    assert argv == ["code", "--goto", "/my papers/a.tex:42:3"]  # a space in the path stays one arg
    with pytest.raises(synctex.Unavailable):
        synctex.editor_argv(src, "   ")
    with pytest.raises(synctex.Unavailable):
        synctex.editor_argv(src, "vim 'unclosed")


def test_missing_synctex_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))  # nothing to run there
    with pytest.raises(synctex.Unavailable, match="not found"):
        synctex.view(str(tmp_path / "x.pdf"), 1, 0, "x.tex")
    with pytest.raises(synctex.Unavailable, match="not found"):
        synctex.edit(str(tmp_path / "x.pdf"), 0, 10, 10)


# ------------------------------------------------------------------ the socket
@pytest.fixture
def pdf_path(tmp_path):
    p = tmp_path / "paper.pdf"
    p.write_bytes(b"%PDF-1.4\n")
    return str(p)


def test_send_receive_roundtrip(pdf_path):
    got = synctex.listen(pdf_path)
    assert got is not None
    server, path = got
    try:
        assert synctex.send(pdf_path, "12:0:/a/b.tex")
        assert synctex.receive(server) == "12:0:/a/b.tex"
        assert synctex.receive(server) is None  # nothing else waiting
    finally:
        synctex.close(got)
    assert not os.path.exists(path)
    assert not synctex.send(pdf_path, "12:0:/a/b.tex")  # nobody listening any more


def test_second_window_leaves_the_socket_to_the_first(pdf_path):
    first = synctex.listen(pdf_path)
    try:
        assert synctex.listen(pdf_path) is None
    finally:
        synctex.close(first)


def test_stale_socket_is_taken_over(pdf_path):
    path = synctex.socket_path(pdf_path)
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(path)  # a killed kpdf leaves its socket file behind
    dead.close()
    assert os.path.exists(path)
    got = synctex.listen(pdf_path)
    assert got is not None
    synctex.close(got)


def test_cli_hands_over_to_the_open_window(pdf_path):
    got = synctex.listen(pdf_path)
    try:
        r = subprocess.run(
            [sys.executable, "-m", "kpdf", "--synctex-forward", "5:2:/a/b.tex", pdf_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr
        assert synctex.receive(got[0]) == "5:2:/a/b.tex"
    finally:
        synctex.close(got)


def test_cli_rejects_a_bad_request(pdf_path):
    r = subprocess.run(
        [sys.executable, "-m", "kpdf", "--synctex-forward", "nope", pdf_path],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode != 0
    assert "LINE:COLUMN:FILE.tex" in r.stderr


# ------------------------------------------------------------------ the viewer
@pytest.fixture
def viewer(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    v.resize(600, 500)
    v.show()
    qapp.processEvents()
    yield v
    v.close()


def test_forward_search_over_the_socket(viewer, monkeypatch):
    calls = []

    def fake_view(pdf, line, col, tex):
        calls.append((line, col, tex))
        return [(3, (50.0, 108.0, 300.0, 118.0)), (3, (50.0, 94.0, 300.0, 104.0))]

    monkeypatch.setattr(synctex, "view", fake_view)
    sy_before = viewer.sy
    assert synctex.send(viewer.path, "9:0:/papers/main.tex")
    assert wait_until(lambda: viewer._sync is not None)
    assert calls == [(9, 0, "/papers/main.tex")]
    page, boxes = viewer._sync
    assert page == 3 and len(boxes) == 2
    top = viewer.tops[3] + 94.0 * viewer.zoom  # the topmost box is the one brought into view
    assert viewer.sy < top < viewer.sy + viewer.height()
    QTest.keyClick(viewer, Qt.Key.Key_Backspace)  # back to where the search came from
    assert viewer.sy == pytest.approx(sy_before)


def test_forward_search_moves_a_shown_cursor(viewer, monkeypatch):
    monkeypatch.setattr(synctex, "view", lambda *a: [(3, (50.0, 108.0, 300.0, 118.0))])
    QTest.keyClick(viewer, "v")
    assert viewer.cursor is not None and viewer.cursor[0] == 0
    viewer.forward_search("9:0:/papers/main.tex")
    assert viewer.cursor[0] == 3


def test_forward_search_failure_is_a_message(viewer, monkeypatch):
    def unavailable(*a):
        raise synctex.Unavailable("synctex not found (it comes with TeX Live)")

    monkeypatch.setattr(synctex, "view", unavailable)
    viewer.forward_search("9:0:/papers/main.tex")
    assert viewer._sync is None and "synctex not found" in viewer.flash
    viewer.forward_search("garbage")
    assert "bad request" in viewer.flash


def test_E_opens_the_cursor_word_in_the_editor(viewer, monkeypatch):
    asked, ran = [], []

    def fake_edit(pdf, page, x, y):
        asked.append((page, x, y))
        return synctex.Source("/papers/main.tex", 42, -1)

    monkeypatch.setattr(synctex, "edit", fake_edit)
    monkeypatch.delenv("KPDF_SYNCTEX_EDITOR", raising=False)
    monkeypatch.setattr(
        QProcess, "startDetached", lambda prog, args: (ran.append([prog, *args]), (True, 1))[1]
    )
    QTest.keyClick(viewer, "v")
    x0, y0, x1, y1, _ = viewer.page_text.word(viewer.cursor)
    QTest.keyClick(viewer, "E")
    assert asked == [(viewer.cursor[0], (x0 + x1) / 2, (y0 + y1) / 2)]
    assert ran == [["nvim", "--headless", "-c", "VimtexInverseSearch 42 '/papers/main.tex'"]]
    assert viewer.flash == "main.tex:42"


def test_window_stops_listening_when_closed(qapp, paper_pdf):
    v = Viewer(paper_pdf)
    path = v._ipc[1]
    assert os.path.exists(path)
    v.close()
    assert not os.path.exists(path)


# ------------------------------------------------------------------ the real thing
TEX = r"""\documentclass{article}
\begin{document}
First paragraph on page one.
\newpage
Here is the line we look for.
\end{document}
"""


@pytest.mark.skipif(
    not (shutil.which("pdflatex") and shutil.which("synctex")), reason="needs pdflatex and synctex"
)
def test_real_synctex_both_ways(qapp, tmp_path):
    (tmp_path / "doc.tex").write_text(TEX)
    subprocess.run(
        ["pdflatex", "-synctex=1", "-interaction=nonstopmode", "doc.tex"],
        cwd=tmp_path,
        capture_output=True,
        timeout=120,
        check=True,
    )
    pdf, tex = str(tmp_path / "doc.pdf"), str(tmp_path / "doc.tex")
    (page, box), *_ = synctex.view(pdf, 5, 0, tex)
    assert page == 1
    src = synctex.edit(pdf, page, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    assert src.input == tex and src.line == 5

    v = Viewer(pdf)
    v.show()
    qapp.processEvents()
    t = time.perf_counter()
    v.forward_search(f"5:0:{tex}")
    assert time.perf_counter() - t < 1.0
    assert v._sync is not None and v._sync[0] == 1
    v.close()
