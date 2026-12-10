"""SyncTeX: jump between the LaTeX source and the PDF, both ways.  No Qt and no PyMuPDF in here.

* Forward (editor -> PDF): vimtex runs ``kpdf --synctex-forward LINE:COL:FILE.tex paper.pdf``.  If a
  kpdf already shows that PDF, the request is handed to it over a Unix socket and the new process
  exits straight away, before Qt or PyMuPDF are imported; otherwise it opens the PDF itself.  Either
  way ``synctex view`` turns the line into boxes on a page, which the viewer scrolls to and flashes.
* Inverse (PDF -> editor): E asks ``synctex edit`` which source line made the word under the cursor
  and runs the editor command (``KPDF_SYNCTEX_EDITOR``, vimtex's inverse search by default) on it.

Both need the ``synctex`` command (TeX Live) and a PDF compiled with ``-synctex=1``, which latexmk
under vimtex does by default.  Every running kpdf listens on one socket per open PDF, in
``$XDG_RUNTIME_DIR/kpdf``; that costs one file descriptor and no time.
"""

# Only what the hand-off needs is imported up here: `kpdf --synctex-forward` for a PDF that is already
# open runs on every \lv, so it imports this module and nothing else.  subprocess, shlex and
# tempfile (about half the import time) are imported where they are used.
import contextlib
import errno
import hashlib
import os
import socket
from collections import namedtuple

EDITOR = "nvim --headless -c \"VimtexInverseSearch %{line} '%{input}'\""
TIMEOUT = 5  # s; synctex answers in milliseconds, this only guards against a hung process
MAX_MSG = 64 * 1024  # a forward request is one line; anything longer is not one of ours

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in pt, top-left origin (as PyMuPDF)


class Unavailable(Exception):
    """synctex is missing, failed or found nothing.  str() is meant for the status line."""


# input: absolute path of the .tex file; line: 1-based; column: 0-based, or -1 when synctex does
# not know.  (collections.namedtuple: typing.NamedTuple would add ~10 ms to the hand-off.)
Source = namedtuple("Source", "input line column")


def parse_spec(spec: str) -> tuple[int, int, str]:
    """'12:3:/a/b.tex' -> (12, 3, '/a/b.tex'), the argument of --synctex-forward (and what goes over
    the socket).  The file comes last, so a colon in its path is fine.  ValueError if malformed."""
    line, col, tex = spec.split(":", 2)
    line, col = int(line), int(col)
    if line < 1 or not tex.strip():
        raise ValueError(spec)
    return line, max(col, 0), tex


def _records(out: str) -> list[dict[str, str]]:
    """The 'Key:value' records between 'SyncTeX result begin' and '... end'; each starts at Output."""
    recs: list[dict[str, str]] = []
    inside = False
    for line in out.splitlines():
        if line.startswith("SyncTeX result begin"):
            inside = True
        elif line.startswith("SyncTeX result end"):
            inside = False
        elif inside and ":" in line:
            key, val = line.split(":", 1)
            if key == "Output":
                recs.append({})
            if recs:
                recs[-1][key] = val
    return recs


def parse_view(out: str) -> list[tuple[int, Box]]:
    """Boxes from ``synctex view`` output, as (0-based page, box), in the order synctex gave them.

    h is the box's left edge, v its bottom (baseline + depth), W its width and H its height + depth,
    all in big points from the top-left corner of the page, which is PyMuPDF's page space."""
    boxes = []
    for r in _records(out):
        try:
            page, h, v = int(r["Page"]) - 1, float(r["h"]), float(r["v"])
            w, ht = abs(float(r["W"])), abs(float(r["H"]))
        except (KeyError, ValueError):
            continue
        if page >= 0:
            boxes.append((page, (h, v - max(ht, 1.0), h + max(w, 1.0), v)))
    return boxes


def parse_edit(out: str, pdf_dir: str = "") -> Source | None:
    """The source position from ``synctex edit`` output; a relative Input is taken from pdf_dir."""
    for r in _records(out):
        try:
            path, line = r["Input"], int(r["Line"])
            col = int(r.get("Column", "-1"))
        except (KeyError, ValueError):
            continue
        if path and line > 0:
            return Source(os.path.normpath(os.path.join(pdf_dir, path)), line, col)
    return None


def _run(*args: str):
    import subprocess

    try:
        return subprocess.run(
            ["synctex", *args], capture_output=True, text=True, errors="replace", timeout=TIMEOUT
        )
    except FileNotFoundError:
        raise Unavailable("synctex not found (it comes with TeX Live)") from None
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise Unavailable(f"synctex failed: {ex}") from None


def view(pdf: str, line: int, col: int, tex: str) -> list[tuple[int, Box]]:
    """Where a source line ended up in the PDF: [(0-based page, box)], possibly several boxes."""
    r = _run("view", "-i", f"{line}:{col}:{tex}", "-o", os.path.abspath(pdf))
    boxes = parse_view(r.stdout)
    if not boxes:
        name = os.path.basename(tex)
        raise Unavailable(f"synctex: nothing for {name}:{line} (compiled with -synctex=1?)")
    return boxes


def edit(pdf: str, page: int, x: float, y: float) -> Source:
    """The source line behind the point (x, y) of a 0-based page."""
    pdf = os.path.abspath(pdf)
    r = _run("edit", "-o", f"{page + 1}:{x:.2f}:{y:.2f}:{pdf}")
    src = parse_edit(r.stdout, os.path.dirname(pdf))
    if src is None:
        raise Unavailable("synctex: no source here (compiled with -synctex=1?)")
    return src


def editor_argv(src: Source, template: str | None = None) -> list[str]:
    """The editor command for a source position, as an argument list (no shell involved).

    The template is KPDF_SYNCTEX_EDITOR (else EDITOR), with %{input}, %{line} and %{column}
    (zathura's spelling) replaced inside each word."""
    import shlex

    if template is None:
        template = os.environ.get("KPDF_SYNCTEX_EDITOR") or EDITOR
    try:
        words = shlex.split(template)
    except ValueError as ex:
        raise Unavailable(f"KPDF_SYNCTEX_EDITOR: {ex}") from None
    if not words:
        raise Unavailable("KPDF_SYNCTEX_EDITOR is empty")
    subs = {"%{input}": src.input, "%{line}": str(src.line), "%{column}": str(max(src.column, 0))}
    out = []
    for w in words:
        for key, val in subs.items():
            w = w.replace(key, val)
        out.append(w)
    return out


# ------------------------------------------------------------------ one socket per open PDF
def _socket_dir() -> str | None:
    """A directory only this user can use, for the sockets; None if there is no safe one."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        d = os.path.join(base, "kpdf")
    else:
        import tempfile

        d = os.path.join(tempfile.gettempdir(), f"kpdf-{os.getuid()}")
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.stat(d)
    except OSError:
        return None
    if st.st_uid != os.getuid() or st.st_mode & 0o077:  # e.g. planted in /tmp by someone else
        return None
    return d


def socket_path(pdf: str) -> str | None:
    d = _socket_dir()
    if d is None:
        return None
    key = hashlib.blake2b(os.fsencode(os.path.realpath(pdf)), digest_size=8).hexdigest()
    return os.path.join(d, f"{key}.sock")


def _connect(path: str) -> socket.socket | None:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(path)
    except OSError:
        s.close()
        return None
    return s


def send(pdf: str, spec: str) -> bool:
    """Hand a forward search to the kpdf showing pdf.  False if none is running."""
    path = socket_path(pdf)
    s = _connect(path) if path else None
    if s is None:
        return False
    with s:
        try:
            s.sendall(spec.encode() + b"\n")
        except OSError:
            return False
    return True


def listen(pdf: str) -> tuple[socket.socket, str] | None:
    """A non-blocking listening socket for pdf and its path, or None when another live kpdf already
    has the PDF open (it keeps receiving the requests) or there is nowhere safe to put one."""
    path = socket_path(pdf)
    if path is None:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            s.bind(path)
        except OSError as ex:
            if ex.errno != errno.EADDRINUSE:
                raise
            live = _connect(path)
            if live is not None:  # another window has this PDF: leave it the requests
                live.close()
                s.close()
                return None
            os.unlink(path)  # left behind by a kpdf that was killed
            s.bind(path)
        s.listen(4)
        s.setblocking(False)
    except OSError:
        s.close()
        return None
    return s, path


def receive(server: socket.socket) -> str | None:
    """Read one request from a listening socket that has a connection waiting (None if there is
    none after all).  The sender writes one short line and closes, so this never waits long."""
    try:
        conn, _ = server.accept()
    except OSError:
        return None
    data = b""
    with conn:
        conn.settimeout(1.0)
        with contextlib.suppress(OSError):  # keep what arrived
            while len(data) < MAX_MSG and (chunk := conn.recv(4096)):
                data += chunk
    return data.decode(errors="replace").strip() or None


def close(listener: tuple[socket.socket, str] | None) -> None:
    """Stop listening.  The file goes first, so a kpdf opened a moment later can take it over."""
    if listener is None:
        return
    s, path = listener
    with contextlib.suppress(OSError):
        os.unlink(path)
    s.close()
