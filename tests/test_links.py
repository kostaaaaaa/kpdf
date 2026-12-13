import pymupdf

from kpdf.links import HINT_KEYS, collect_links, hint_labels, web_address


def test_paper_links_in_reading_order(paper_pdf):
    with pymupdf.open(paper_pdf) as doc:
        links = collect_links(doc)
    got = [(lk.page, lk.text, lk.dpage) for lk in links]
    assert got == [
        (0, "[1]", 3),
        (0, "[2]", 3),
        (0, "Fig. 1", 2),
        (1, "[3]", 3),
        (1, "[1]", 3),
    ]


def test_web_links_come_in_reading_order_with_the_rest(web_pdf):
    with pymupdf.open(web_pdf) as doc:
        links = collect_links(doc)
    got = [(lk.page, lk.text, lk.uri, lk.dpage) for lk in links]
    assert got == [
        (0, "[1]", "", 1),
        (0, "https://example.org/qec", "https://example.org/qec", -1),
        (0, "author@example.org", "mailto:author@example.org", -1),
        (0, "[2].", "", 1),
        (1, "www.example.org/data", "https://www.example.org/data", -1),
    ]  # the file: link on "today." is left out
    assert [lk.order for lk in links if lk.page == 0] == [0, 1, 2, 3]


def test_only_web_and_mail_addresses_are_opened():
    assert web_address("https://doi.org/10.1/x") == "https://doi.org/10.1/x"
    assert web_address(" HTTP://arxiv.org/abs/1 ") == "HTTP://arxiv.org/abs/1"
    assert web_address("mailto:a@b.org") == "mailto:a@b.org"
    assert web_address("www.example.org") == "https://www.example.org"
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "/home/me/x.pdf", "", None):
        assert web_address(bad) == ""


def test_word_lookup_matches_brute_force(dense_pdf):
    """The bisect-based word lookup must agree with the obvious O(links x words) scan."""
    with pymupdf.open(dense_pdf) as doc:
        links = collect_links(doc)
        assert len(links) == 90
        for lk in links:
            expected = []
            for w in doc[lk.page].get_text("words"):
                cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
                if lk.rect.x0 <= cx <= lk.rect.x1 and lk.rect.y0 <= cy <= lk.rect.y1:
                    expected.append(w[4])
            assert lk.text == " ".join(expected)


def test_hint_labels_are_short_and_prefix_free():
    for n in (0, 1, 3, len(HINT_KEYS), len(HINT_KEYS) + 1, 60, len(HINT_KEYS) ** 2 + 1):
        labels = hint_labels(n)
        assert len(labels) == n and len(set(labels)) == n
        assert all(set(lb) <= set(HINT_KEYS) for lb in labels)
        # none is the start of another, so a label is complete as soon as it is typed
        assert not any(a != b and b.startswith(a) for a in labels for b in labels)
    assert all(len(lb) == 1 for lb in hint_labels(len(HINT_KEYS)))
    assert max(map(len, hint_labels(60))) == 2
