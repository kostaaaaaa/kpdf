# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/).

kpdf is still under developement
[GitHub release](https://github.com/kostaaaaaa/kpdf/releases).

## [3.0.2] - 2026-12-17

### Added
- Spotlight in presentation mode: `Tab` / `Shift-Tab` dims the slide around the next / previous
  equation, figure or table, `F` labels everything on the slide (text too) to spotlight it by its
  label, `z` zooms in until it fills the screen, `Esc` ends it. The things on a slide are found
  from the PDF alone (math fonts, images and drawings with their labels and captions, booktabs
  rules, bullets and paragraphs), leaving out the slide's frame; the outline takes the deck's own
  colour. Moving between things and zooming glide; a zoomed slide is rendered again at its size.

### Changed
- No search while presenting: `f` does nothing there, and a search in progress ends when
  presenting starts, so its matches no longer mark the slides.

## [3.0.1] - 2026-12-13

### Added
- Dark mode (`i`) is remembered: kpdf starts in the mode it was last left in, for every PDF, and
  switching PDFs from the hotbar no longer turns it off. `KPDF_STATE_DIR=off` keeps it from being
  stored.
- `y` with a citation selected (`/`, `?` or `F`) copies the reference list entry it points at, as one
  line of prose without its `[12]`; with a web link selected it copies the address.
- Forward history (`Ctrl-i`): goes forward again after `Backspace` / `Ctrl-o`, as in vim's jump
  list. A new jump (link, search, page number, contents) forgets the way forward.
- Desktop entry and a placeholder icon (`packaging/`), installed by the Arch PKGBUILD. Windows
  are titled `kpdf - paper.pdf` and docks show kpdf instead of `python3`.
- Web links: `F` labels DOI, arXiv, URL and e-mail links too. Typing one's label shows its address
  on the status line and `Enter` opens it in the browser; `/` and `?` still only cycle through the
  links inside the PDF. Only `http`, `https` and `mailto` links are opened, never files or programs.
- Link hints (`F`): every link on screen gets a short home-row label, and typing one previews that
  link as `/` would, so `Enter` follows it and `/` `?` carry on from it.
- Word cursor (`v`): a vim-style cursor on the text with word, line and sentence motions
  (`h j k l w b 0 $ ( )`), visual selection of words or lines (`v` / `V`, `is` for a sentence,
  `o`), and `y` to yank to the clipboard. Reading order follows the columns of two-column papers.
- SyncTeX, both ways. `kpdf --synctex-forward LINE:COL:FILE.tex paper.pdf` (vimtex's `\lv`)
  scrolls to the source line and highlights it, reusing the kpdf that already shows the PDF;
  `E` opens the source of the word under the cursor in the editor (`KPDF_SYNCTEX_EDITOR`,
  vimtex's inverse search by default).
- `kpdf --version`.
- Test suite (link extraction, CLI, import-weight guards, offscreen key-driven smoke tests).
- GitHub Actions CI (lint, format check, tests on Python 3.12 to 3.14, build, weekly dependency
  audit), a release workflow that attaches the build to a GitHub release for every `v*` tag, and
  Dependabot.

### Changed
- The window's first frame is drawn before any idle work starts (link scanning, the help layout),
  and the PDF hotbar is built on the first `Ctrl-\`, so a folder full of PDFs no longer slows
  opening one.
- The Arch PKGBUILD builds the newest release tag, so it needs no edit from one release to the
  next.
- The window's code is split by feature (`linkview.py`, `searchview.py`, `cursorview.py`,
  `tocview.py`, `presentview.py`, `syncview.py`, `livereload.py`), with shared colours in
  `style.py`; the PDF hotbar's module is `hotbar.py`.
- `i` is a dark mode instead of a colour negative: lightness is inverted but hues are kept (red
  links stay red, plot lines keep the colours their captions name), black and white become dark
  and light grey, and photos are left as they are.
- Requires Python 3.12 or newer.
- Source moved to a `src/kpdf/` package layout; the `kpdf` command is unchanged.
- Faster startup: the window now appears before internal links are scanned (links are collected
  page by page in idle time, and finished on demand if you navigate sooner), and each link looks up
  its text by vertical position instead of scanning every word on the page.
- PyMuPDF 2.x's optional layout import (ONNX, unused here) is blocked, which removes roughly
  0.5 s of import time.
- `/` and `?` no longer stall: the References heading is looked for in idle time instead of on
  the first preview, each page's figures and drawings are read once, and after every press the
  next preview (and the page it scrolls to) is prepared while you read. The window opens faster:
  the search box is built on first use.
- `kpdf --help` prints the same key list as the in-app help instead of a separate, older copy.
- Link scanning and previews moved out of `viewer.py` into `links.py` and `preview.py`.

### Removed
- `pre-commit` from the development tools: CI runs the same checks.

### Fixed
- A link to an unnumbered section (`\section*`, named `section*.N`) previews that section instead
  of an equation or figure further down the page.
- A PDF opened for the first time starts at the top of page 1 instead of a little way down it.

[3.0.1]: https://github.com/kostaaaaaa/kpdf/releases/tag/v3.0.1
