# kpdf

A small, keyboard-driven PDF viewer. Press `/` or `?` to cycle through a document's internal links
(citations, figures, tables, equations, sections) and get an instant preview of the destination
without leaving the page you are reading.

Built with [PyMuPDF](https://pymupdf.readthedocs.io/) and [PyQt6](https://www.riverbankcomputing.com/software/pyqt/).

## Install

Install it once as an isolated tool; no virtualenv to activate, and `kpdf` works from any directory:

```sh
# straight from GitHub
uv tool install git+https://github.com/kostaaaaaa/kpdf
# or: pipx install git+https://github.com/kostaaaaaa/kpdf

kpdf paper.pdf
```

On Arch Linux: `sudo pacman -S uv` (or `python-pipx`), then make sure `~/.local/bin` is on your `PATH`
(fish: `fish_add_path ~/.local/bin`).

A `uv` / `pipx` install has no desktop entry; for kpdf's icon in docks and "Open with", copy
`packaging/kpdf.desktop` to `~/.local/share/applications/` and `packaging/kpdf.svg` to
`~/.local/share/icons/hicolor/scalable/apps/`.

An Arch package is optional: from a clone, `cd packaging/arch && makepkg -si` builds the newest
release (desktop entry and icon included); run it again to update. It uses Arch's PyMuPDF, whose `python-mupdf` ships without compiled bytecode, so
each start takes about a second longer until you compile it once (again after it upgrades):
`sudo python -m compileall -q /usr/lib/python3*/site-packages/mupdf`.

Requires Python 3.12 or newer.

### Navigation

| Key | Action |
| --- | --- |
| `h` `j` `k` `l` | scroll left / down / up / right |
| `J` / `K` | next / previous page |
| `t` / `b` | top / bottom of the current page |
| `T` / `B` | top of first / bottom of last page |
| `<number>` | jump to that page (`Enter` jumps now) |
| `Ctrl-d` / `Ctrl-u` | half screen down / up |
| `Space` / `PageDown` / `PageUp` | screen down / up |
| `Backspace` / `Ctrl-o` | go back (after a link, search or jump) |
| `Ctrl-i` | go forward again (undoes a go back) |
| `c` | table of contents: `j` `k` move, a number picks an entry, `Enter` jumps, `Esc` closes |

### View

| Key | Action |
| --- | --- |
| `w` / `s` | fit width / fit height |
| `+` / `-` | zoom in / out |
| `i` | dark mode: light grey text on dark grey, colours keep their hue, photos stay as they are |

Dark mode is remembered: kpdf starts the way you last left it, whichever PDF you open. It is kept in
`~/.local/state/kpdf/` with the place you stopped reading each PDF; `KPDF_STATE_DIR=off` remembers
neither.

### Links

| Key | Action |
| --- | --- |
| `/` `?` | cycle forward / backward through links, with a preview |
| `Tab` / `Shift-Tab` | same as `/` and `?` |
| `F` | label every link on screen; type a label to preview that link |
| `Enter` | follow the selected link, or open a web link |
| `y` | copy the reference a selected citation points at, or a web link's address |
| `Esc` | close the preview |

`F` reaches the link you are looking at in a key or two instead of cycling to it. Labels are made
of home-row letters; once a label is typed its link is selected just as `/` would select it, so
`Enter` follows it and `/` `?` carry on from there. A letter that fits no label is ignored and
`Backspace` takes one back; `Esc` or `F` removes the labels, and any other key removes them and does
what it always does. With a single link on screen, `F` selects it straight away.

Web links (DOIs, arXiv, URLs, e-mail addresses) get labels too, but `/` and `?` leave them out.
Typing a web link's label highlights it and shows its address on the status line; `Enter` opens it
in your browser (an e-mail address in your mail program), and `/` `?` carry on from it to the
links inside the PDF. Only `http`, `https` and `mailto` links are opened: links to files or
programs on your computer are never offered.

`y` copies the entry in the reference list a citation points at, as one line of prose with its
`[12]` taken off, ready to paste into a search engine or your notes. With a web link it copies the
address (an e-mail address without `mailto:`). Other links (figures, equations, sections) have no
single piece of text to copy, so `y` leaves the clipboard alone for them.

### Search

| Key | Action |
| --- | --- |
| `f` | open the search box; `Enter` runs it |
| `n` / `N` | next / previous match |
| `Esc` | leave the search |

### Cursor

A vim-style cursor on the text, to keep your place while reading and to copy from the page.
While it is shown, `h` `j` `k` `l` `w` `b` move the cursor instead of scrolling; everything else
(scrolling, zoom, search, links) still works and the cursor follows the view. With the cursor
shown, `n` / `N` take it to the next / previous search match.

| Key | Action |
| --- | --- |
| `v` | show the cursor (on the search match in view, else the first word on screen) |
| `h` / `l`, `b` / `w` | previous / next word |
| `j` / `k` | line below / above (columns are followed in reading order) |
| `0` / `$` | start / end of the line |
| `(` / `)` | previous / next sentence |
| `v` / `V` | select words / whole lines from the cursor (`V` also starts one straight away) |
| `is` | while selecting: select the sentence the cursor is in |
| `o` | go to the other end of the selection |
| `y` | yank the selection (or the word under the cursor) to the clipboard; a link being previewed comes first |
| `Esc` | end the selection; again to hide the cursor |

Yanked text is joined into running prose: words hyphenated at a line break are put back together
and ligatures are spelled out. A line selection (`V`) keeps the line breaks.

### SyncTeX (LaTeX)

Jump from the line you are editing to the PDF, and from the PDF back to the source. Needs the
`synctex` command (part of TeX Live) and a PDF compiled with `-synctex=1`, which latexmk under
vimtex does by default.

| Key | Action |
| --- | --- |
| `E` | open the source of the word under the cursor (or the first word on screen) in your editor |

With vimtex, add the options line to your config:

```lua
vim.g.vimtex_view_method = "general"
vim.g.vimtex_view_general_viewer = "kpdf"
vim.g.vimtex_view_general_options = "--synctex-forward @line:@col:@tex @pdf"
```

`\lv` (`:VimtexView`) then scrolls kpdf to the line under nvim's cursor and highlights it for a
moment. If a kpdf already shows the PDF, that window is used instead of a new one opening, and
`Backspace` takes it back to where you were.

`E` runs `nvim --headless -c "VimtexInverseSearch %{line} '%{input}'"`, which takes the running nvim
to that line. For another editor set `KPDF_SYNCTEX_EDITOR`, e.g.
`export KPDF_SYNCTEX_EDITOR="code --goto %{input}:%{line}"`; `%{input}`, `%{line}` and `%{column}`
are filled in.

### Presentation

| Key | Action |
| --- | --- |
| `p` | toggle presentation mode (fullscreen, one slide at a time) |
| `j` `l` `J` `Space` | next slide |
| `k` `h` `K` `PageUp` | previous slide |
| `w` `s` `+` `-` | locked while presenting: the size never changes |

### Files

| Key | Action |
| --- | --- |
| `Ctrl-\` | show / hide the PDF hotbar; `h` `j` `k` `l` select, `Enter` opens |

### Other

| Key | Action |
| --- | --- |
| `` ` `` | show / hide this help (`Esc` also closes it) |
| `q` | quit |
`kpdf --help` prints the same list; `kpdf --version` prints the installed version.

## Development

```sh
git clone https://github.com/kostaaaaaa/kpdf && cd kpdf
uv sync                    # creates .venv with the project (editable) and dev tools
uv run kpdf some.pdf       # run from the working tree
uv run pytest              # tests run headless (QT_QPA_PLATFORM=offscreen is set for you)
uv run ruff check .        # lint
uv run ruff format .       # format
```

Test PDFs are generated on the fly in `tests/conftest.py`; please do not commit papers.

On Linux CI or a bare machine, Qt needs a few system libraries even when running headless:
`libegl1 libgl1 libopengl0 libxkbcommon0 libdbus-1-3 libfontconfig1`.

### PyMuPDF's layout import is blocked

PyMuPDF 2.x imports an ONNX-based layout analysis stack whenever `pymupdf` is imported, which adds
roughly half a second to every launch and pulls in numpy and onnxruntime. kpdf does not use it, so
`kpdf/__init__.py` blocks that import before anything loads PyMuPDF.
`tests/test_import_weight.py` guards against this regressing.

### Layout

Modules without Qt hold the logic and are tested on their own: `links.py` and `preview.py` (links
and what their previews show), `cursor.py` (words in reading order), `search.py`, `synctex.py`,
`state.py` (what is remembered) and `helptext.py`. The window is `viewer.py`, which keeps the
keymap and the painting; each feature's part of it is a module of its own (`linkview.py`,
`searchview.py`, `cursorview.py`, `tocview.py`, `presentview.py`, `syncview.py`, `livereload.py`),
and `style.py` has the colours they share.

### Releasing

The version comes from the git tag alone (setuptools-scm), so a release is:

```sh
git tag vX.Y.Z && git push origin vX.Y.Z
```

The release workflow builds the package and attaches it to a GitHub release with generated notes,
and `makepkg -si` in `packaging/arch` picks the new tag up by itself. Dependabot proposes
dependency and GitHub Actions updates weekly; CI runs the tests on Python 3.12 to 3.14 and a
dependency audit every week, so a new advisory shows up without any code change.

## License

AGPL-3.0-or-later; see [LICENSE](LICENSE). kpdf depends on PyQt6 (GPL) and PyMuPDF (AGPL), which
is why it is licensed this way. If you want different terms, both libraries offer commercial licenses.
