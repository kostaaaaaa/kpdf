"""kpdf - keyboard-driven PDF viewer with citation / equation / figure link previews."""

import os
import sys

__all__ = ["main"]


def main():
    """The kpdf command.  Qt and PyMuPDF are imported only once a window is really needed, so a
    SyncTeX forward search for a PDF that is already open (vimtex's \\lv) is handed to that window
    and this process is gone in a few milliseconds."""
    args = sys.argv[1:]
    if args in (["-V"], ["--version"]):
        from importlib.metadata import PackageNotFoundError, version

        try:
            print(f"kpdf {version('kpdf')}")
        except PackageNotFoundError:
            print("kpdf (not installed)")
        return
    forward = None
    if "--synctex-forward" in args:
        i = args.index("--synctex-forward")
        forward = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
    if len(args) != 1 or args[0] in ("-h", "--help"):
        from .viewer import __doc__ as usage

        print(usage)
        sys.exit(0 if args else 1)
    path = os.path.expanduser(args[0])
    if not os.path.isfile(path):
        sys.exit(f"kpdf: no such file: {args[0]}")
    if forward is not None:
        from . import synctex

        try:
            synctex.parse_spec(forward)
        except ValueError:
            sys.exit("kpdf: --synctex-forward wants LINE:COLUMN:FILE.tex")
        if synctex.send(path, forward):
            return
    from .viewer import run

    run(path, forward)
