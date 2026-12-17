# kpdf

A small, keyboard-driven PDF viewer. Press `/` or `?` to cycle through a document's internal links
(citations, figures, tables, equations, sections) and get an instant preview of the destination
without leaving the page you are reading.

Built with [PyMuPDF](https://pymupdf.readthedocs.io/) and [PyQt6](https://www.riverbankcomputing.com/software/pyqt/).

## Install

On Arch Linux, kpdf has its own pacman repository. Add it once:

```sh
curl -LO https://github.com/kostaaaaaa/kpdf/releases/download/repo/kpdf.asc
sudo pacman-key --add kpdf.asc
sudo pacman-key --lsign-key D302D8F5C488DF044FA5954865846F8CF5D1D169
printf '\n[kpdf]\nServer = https://github.com/kostaaaaaa/kpdf/releases/download/repo\n' | sudo tee -a /etc/pacman.conf
sudo pacman -Syu kpdf
```

After that, `sudo pacman -Syu` keeps kpdf up to date with the rest of the system, and
`sudo pacman -R kpdf` removes it. The package uses Arch's PyQt6 and PyMuPDF and brings a desktop
entry and an icon. To build it yourself instead, run `makepkg -si` in `packaging/arch` of a clone;
it builds the newest release, and running it again updates.

Arch's `python-mupdf` ships without compiled bytecode, which would add about a second to every
start, so the package includes a pacman hook that compiles it once, again whenever `python-mupdf`
is upgraded, and deletes it when `python-mupdf` is removed.

Elsewhere, install it once as an isolated tool; no virtualenv to activate, and `kpdf` works from
any directory:

```sh
# straight from GitHub
uv tool install git+https://github.com/kostaaaaaa/kpdf
# or: pipx install git+https://github.com/kostaaaaaa/kpdf

kpdf paper.pdf
```

Make sure `~/.local/bin` is on your `PATH` (fish: `fish_add_path ~/.local/bin`).

A `uv` / `pipx` install has no desktop entry; for kpdf's icon in docks and "Open with", copy
`packaging/kpdf.desktop` to `~/.local/share/applications/` and `packaging/kpdf.svg` to
`~/.local/share/icons/hicolor/scalable/apps/`.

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
| `Tab` / `Shift-Tab` | spotlight the next / previous equation, figure or table |
| `F` | label everything on the slide; type a label to spotlight it |
| `z` | zoom in on the spotlight until it fills the screen; again to zoom back out |
| `Esc` | end the spotlight |
| `w` `s` `+` `-` | locked while presenting: the size never changes |
| `f` | no search while presenting: a search in progress ends when presenting starts |

The spotlight points the audience at one thing on a slide without a laser pointer: the rest of the
slide dims around it. kpdf finds the things on a slide by where they are drawn, so it needs nothing
in your LaTeX: display equations (by their math fonts), figures (images and drawings such as TikZ
pictures and quantikz circuits, with their labels and a `Fig.` caption underneath), booktabs tables,
and blocks of text (a bullet with its wrapped lines, a paragraph). A slide's frame is left out:
title and progress bars, the footline, navigation symbols. The outline takes the colour of the
deck's own title or progress bar.

`Tab` steps through the equations, figures and tables in reading order (on a slide with none of
those, through the text), and past the last one the light goes out, so on a slide with a single
equation `Tab` turns it on and off. `F` labels everything, text included, the way it labels links
outside presentation mode. Moving the light to another thing glides there, zoomed in or not; once
zoomed in, the slide is rendered again at the new size, so it stays sharp. Going to another slide
ends the spotlight. While presenting, `/` and `?` still cycle through the slide's links.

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
`showcase.py` (what is on a slide, for the spotlight), `state.py` (what is remembered) and
`helptext.py`. The window is `viewer.py`, which keeps the keymap and the painting; each feature's
part of it is a module of its own (`linkview.py`, `searchview.py`, `cursorview.py`, `tocview.py`,
`presentview.py`, `spotview.py`, `syncview.py`, `livereload.py`), and `style.py` has the colours
they share.

### Releasing

The version comes from the git tag alone (setuptools-scm), so a release is:

```sh
git tag vX.Y.Z && git push origin vX.Y.Z
```

The release workflow builds the package and attaches it to a GitHub release with generated notes,
and `makepkg -si` in `packaging/arch` picks the new tag up by itself. The pacman repo workflow
builds the Arch package from the new tag, signs it with the `PACMAN_SIGNING_KEY` secret and
publishes it on the release named `repo`, which is the pacman repository. For a change to
`packaging/arch`, bump `pkgrel` in the PKGBUILD: the workflow's daily run publishes it, as it does
a rebuild once Arch moves to a new Python, or run it now from Actions ("Pacman repo", Run
workflow). The tag `repo` belongs to that release; release tags are `v*`. Dependabot proposes
dependency and GitHub Actions updates weekly; CI runs the tests on Python 3.12 to 3.14 and a
dependency audit every week, so a new advisory shows up without any code change.

## License

AGPL-3.0-or-later; see [LICENSE](LICENSE). kpdf depends on PyQt6 (GPL) and PyMuPDF (AGPL), which
is why it is licensed this way. If you want different terms, both libraries offer commercial licenses.
