"""Startup-time regression guards: importing kpdf must stay cheap."""

import os
import subprocess
import sys


def _run(code: str) -> str:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
    )
    return out.stdout.strip()


def test_import_does_not_pull_onnx_stack():
    assert _run("import kpdf.viewer, sys; print('onnxruntime' in sys.modules)") == "False"


def test_synctex_handoff_path_stays_light():
    """A forward search for an open PDF is handed over before Qt or PyMuPDF would be imported."""
    code = (
        "import kpdf, kpdf.synctex, sys; "
        "print(any(m in sys.modules for m in ('PyQt6', 'pymupdf', 'fitz')))"
    )
    assert _run(code) == "False"
