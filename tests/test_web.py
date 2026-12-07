import pymupdf
import pytest
from fastapi.testclient import TestClient

from book_searchie import ocr
from book_searchie.highlight import query_terms, text_spans
from book_searchie.indexer import run_index
from book_searchie.web.app import create_app
from book_searchie.web import opener, render
from book_searchie.web.render import render_epub_chapter

from .conftest import make_epub, make_pdf

H = {"X-Book-Searchie": "1"}


@pytest.fixture
def client(config, db, library):
    make_epub(
        library / "Herbalism" / "Tricky.epub",
        [("Danger", '<p onclick="evil()">Nettle <script>alert(1)</script><a href="javascript:x">soup</a></p>'
                    '<img src="../images/pic.png" alt="a &quot;pic&quot;"><iframe src="http://x"></iframe>')],
    )
    run_index(config, db)
    return TestClient(create_app(config, allowed_hosts=["testserver"]))


def _file_id(db, title):
    return db.conn.execute("SELECT id FROM files WHERE title = ?", (title,)).fetchone()[0]


def test_query_terms():
    terms = query_terms('"Black Cohosh" root* AND NOT valerian OR (x NOT (y z))')
    assert terms == [(("black", "cohosh"), False), (("root",), True), (("x",), False)]
    assert text_spans("The black cohosh roots; Rooted.", terms) == [(4, 16), (17, 22), (24, 30)]


def test_home_and_search(client):
    page = client.get("/")
    assert page.status_code == 200 and "Search 6 books" in page.text
    res = client.get("/", params={"q": '"black cohosh"'})
    assert "Culpeper" in res.text and "<mark>black cohosh</mark>" in res.text
    assert "Page 2" in res.text


def test_search_groups_by_book_and_filters_topic(client):
    res = client.get("/", params={"q": "root OR dovetail"})
    assert res.text.count('<article class="book">') == 3
    res = client.get("/", params={"q": "root OR dovetail", "topic": "Woodwork"})
    assert res.text.count('<article class="book">') == 1


def test_bad_query_shows_message(client):
    res = client.get("/", params={"q": "root AND"})
    assert res.status_code == 200 and "understand that search" in res.text


def test_snippets_are_escaped(client, config, db, library):
    make_pdf(library / "Herbalism" / "Html.pdf", ["Tincture <b>bold</b> & more"])
    run_index(config, db)
    res = client.get("/", params={"q": "tincture"})
    assert "&lt;b&gt;" in res.text and "<b>bold</b>" not in res.text


def test_pdf_viewer_and_image(client, db):
    fid = _file_id(db, "Culpeper")
    res = client.get(f"/view/{fid}/1", params={"q": "cohosh OR echinacea"})
    assert res.status_code == 200
    assert "Page 1 of 2 with matches" in res.text and f"/view/{fid}/2?q=" in res.text
    assert res.text.count('class="hit-box"') == 1  # cohosh is on this page; echinacea isn't
    img = client.get(f"/page/{fid}/1.png", params={"q": "cohosh"})
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get(f"/page/{fid}/99.png").status_code == 404


def test_viewer_bars_stay_on_screen(client, db):
    # Everything above the page itself sits in the sticky header, for PDFs and EPUBs alike.
    for name, seq in (("Culpeper", 1), ("Tricky", 0)):
        res = client.get(f"/view/{_file_id(db, name)}/{seq}", params={"q": "nettle"})
        head, body = res.text.split("<main", 1)
        assert 'class="sticky-head"' in head and 'class="viewer-bar"' in head and 'class="viewer-tools"' in head
        assert "viewer-bar" not in body and "viewer-tools" not in body


def test_match_links_wrap_round(client, db):
    fid = _file_id(db, "Culpeper")  # matches on pages 1 and 2 (seq)
    q = {"q": "cohosh OR echinacea"}
    first = client.get(f"/view/{fid}/1", params=q).text
    assert f'href="/view/{fid}/2?q=cohosh+OR+echinacea"' in first  # next: on to page 2
    assert f'href="/view/{fid}/2?q=cohosh+OR+echinacea#last-wrap"' in first  # previous: round to the end
    last = client.get(f"/view/{fid}/2", params=q).text
    assert f'href="/view/{fid}/1?q=cohosh+OR+echinacea#wrap"' in last  # next: round to the start
    assert f'href="/view/{fid}/1?q=cohosh+OR+echinacea#last"' in last
    # With no matches in the book, there's nowhere to go.
    none = client.get(f"/view/{fid}/1", params={"q": "dovetail"}).text
    assert 'id="next-match"' in none and 'class="btn disabled" id="next-match"' in none


def test_pdf_match_boxes(tmp_path):
    path = make_pdf(tmp_path / "boxes.pdf", ["Nettle tea, then more nettle.\nA phrase of black\ncohosh here."])
    info = render.pdf_page(path, 0, query_terms('nettle OR "black cohosh"'))
    # Three matches in reading order; the phrase spans two lines, so it has two boxes.
    assert [len(m) for m in info.matches] == [1, 1, 2]
    for boxes in info.matches:
        for x0, y0, x1, y1 in boxes:
            assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert info.matches[0][0][1] < info.matches[2][1][1]  # first match is above the phrase's second line
    assert render.pdf_page(path, 0, []).matches == []


def test_match_inside_a_longer_word_is_boxed_on_its_own(tmp_path):
    # "Jointing" contains the letters "joint" but isn't a match; it must not attract a box.
    path = make_pdf(tmp_path / "joint.pdf", ["Jointing. A dovetail-joint and a joint-dovetail-joint. End joint."])
    page = pymupdf.open(path)[0]
    w, h = page.rect.width, page.rect.height
    words = {wd[4]: pymupdf.Rect(wd[:4]) for wd in page.get_text("words")}
    matches = render.pdf_page(path, 0, query_terms("joint")).matches
    boxes = [pymupdf.Rect(x0 * w, y0 * h, x1 * w, y1 * h) for (x0, y0, x1, y1), in matches]
    assert len(boxes) == 4
    inside = ["dovetail-joint", "joint-dovetail-joint.", "joint-dovetail-joint.", "joint."]
    for box, word in zip(boxes, inside):
        assert words[word].contains(box.tl + (1, 1)) and words[word].contains(box.br - (1, 1)), (box, word)
    # Only "joint" is boxed, not the whole word: it's the right-hand part of "dovetail-joint".
    assert boxes[0].x0 > words["dovetail-joint"].x0 + words["dovetail-joint"].width / 2
    # "joint-dovetail-joint." holds two matches, each with its own box, in order.
    assert boxes[1].x1 < boxes[2].x0
    # Trailing punctuation is left out: "joint." is boxed without its full stop.
    assert boxes[3].x1 < words["joint."].x1


def test_oversized_word_boxes_are_fitted_to_the_text():
    # baseline 302, 11.5pt font with ascender 0.8 and descender -0.2
    metrics = (302.0, 11.5, 0.8, -0.2)
    tall = render._fit_to_text(pymupdf.Rect(36, 266, 78, 330), metrics)
    assert (tall.x0, tall.x1) == (36, 78) and tall.y0 == pytest.approx(292.8) and tall.y1 == pytest.approx(304.3)
    normal = pymupdf.Rect(36, 292, 78, 305)
    assert render._fit_to_text(normal, metrics) == normal
    assert render._fit_to_text(normal, None) == normal


def test_pdf_highlight_is_drawn(client, db):
    fid = _file_id(db, "Culpeper")
    plain = client.get(f"/page/{fid}/1.png").content
    marked = client.get(f"/page/{fid}/1.png", params={"q": "cohosh"}).content
    assert plain != marked


def test_epub_viewer_is_sanitised(client, db):
    fid = _file_id(db, "Tricky")
    res = client.get(f"/view/{fid}/0", params={"q": "nettle"})
    assert res.status_code == 200
    chapter = res.text.split('id="chapter"', 1)[1].split('</article>', 1)[0]
    assert "<script" not in chapter and "onclick" not in chapter and "javascript:" not in chapter
    assert "<iframe" not in chapter and "alert(1)" not in chapter
    assert '<mark id="m0">Nettle</mark>' in chapter
    assert f'src="/asset/{fid}?name=OEBPS/images/pic.png"' in chapter
    assert 'alt="a &#34;pic&#34;"' in chapter or 'alt="a &quot;pic&quot;"' in chapter


def test_epub_sanitiser_balances_tags():
    terms = query_terms("x")
    html, marks = _sanitise("<div><p>x <b>y</p><p/>z</div></i><style>p{}</style>", terms)
    assert html == "<div><p><mark id=\"m0\">x</mark> <b>y</b></p><p></p>z</div>" and marks == 1


def _sanitise(source, terms):
    from book_searchie.web.render import _Sanitizer

    s = _Sanitizer(terms, lambda n: n, "")
    s.feed(source)
    s.close()
    return s.result(), s.marks


def test_epub_asset_only_serves_images(client, db, library):
    fid = _file_id(db, "Tricky")
    assert client.get(f"/asset/{fid}", params={"name": "OEBPS/content.opf"}).status_code == 404
    assert client.get(f"/asset/{fid}", params={"name": "../../etc/passwd.png"}).status_code == 404


def test_unknown_book_and_host(client, config):
    assert client.get("/view/9999/0").status_code == 404
    other = TestClient(create_app(config))  # only localhost allowed
    assert other.get("/").status_code == 400


def test_book_outside_library_is_refused(client, config, db, tmp_path):
    fid = _file_id(db, "Joinery")
    outside = make_pdf(tmp_path / "outside.pdf", ["private"])
    db.conn.execute("UPDATE files SET path = ? WHERE id = ?", (str(outside), fid))
    db.conn.commit()
    assert client.get(f"/page/{fid}/0.png").status_code == 404


@pytest.fixture
def opened(monkeypatch):
    """Records files the app asks the OS to open, instead of opening them."""
    calls = []
    monkeypatch.setattr(opener, "open_in_default_app", calls.append)
    return calls


def test_open_file(client, db, library, opened):
    fid = _file_id(db, "Culpeper")
    assert 'id="open-file"' in client.get(f"/view/{fid}/0").text
    assert client.post(f"/api/open/{fid}").status_code == 403  # needs the app's header
    res = client.post(f"/api/open/{fid}", headers=H)
    assert res.status_code == 200 and res.json() == {"opened": "Culpeper.pdf"}
    assert opened == [(library / "Herbalism" / "Culpeper.pdf").resolve()]
    assert client.post("/api/open/9999", headers=H).status_code == 404


def test_open_file_refuses_non_books_and_outsiders(client, db, library, tmp_path, opened):
    fid = _file_id(db, "Joinery")
    script = library / "Woodwork" / "run.bat"
    script.write_text("echo hi")
    db.conn.execute("UPDATE files SET path = ? WHERE id = ?", (str(script), fid))
    db.conn.commit()
    assert client.post(f"/api/open/{fid}", headers=H).status_code == 400
    outside = make_pdf(tmp_path / "outside.pdf", ["private"])
    db.conn.execute("UPDATE files SET path = ? WHERE id = ?", (str(outside), fid))
    db.conn.commit()
    assert client.post(f"/api/open/{fid}", headers=H).status_code == 404
    assert opened == []


def test_open_file_reports_failure(client, db, monkeypatch):
    def fail(path):
        raise opener.OpenFailed("Couldn't open the file: no app for this type")

    monkeypatch.setattr(opener, "open_in_default_app", fail)
    res = client.post(f"/api/open/{_file_id(db, 'Culpeper')}", headers=H)
    assert res.status_code == 500 and "no app" in res.json()["error"]


def test_open_file_is_local_mode_only(client, config, db, opened):
    config.mode = "network"  # `client` above has built the index; make a network-mode app over it
    client = TestClient(create_app(config, allowed_hosts=["testserver"]))
    fid = _file_id(db, "Culpeper")
    assert 'id="open-file"' not in client.get(f"/view/{fid}/0").text
    assert client.post(f"/api/open/{fid}", headers=H).status_code == 404
    assert opened == []


def ocr_installed(monkeypatch, installed: bool) -> None:
    """Whether OCRmyPDF looks installed, whatever this machine has."""
    def check():
        if not installed:
            raise ocr.OcrUnavailable("OCRmyPDF isn't installed.")
    monkeypatch.setattr("book_searchie.web.app.check_available", check)


def test_problems_page(client, config, db, library, monkeypatch):
    ocr_installed(monkeypatch, True)
    make_pdf(library / "Herbalism" / "Scanned.pdf", ["", ""])
    run_index(config, db)
    res = client.get("/problems")
    assert res.status_code == 200
    assert "Scanned books" in res.text and "Herbalism/Scanned.pdf" in res.text
    assert '<span class="badge">1</span>' in res.text
    # One small book: no "about 0 minutes" or "OCR all 1 book".
    assert "2 pages" in res.text and "under a minute" in res.text and ">OCR this book</button>" in res.text
    assert "OCR isn't set up yet" not in res.text


def test_problems_page_without_ocr_says_how_to_set_it_up(client, config, db, library, monkeypatch):
    ocr_installed(monkeypatch, False)
    make_pdf(library / "Herbalism" / "Scanned.pdf", ["", ""])
    run_index(config, db)
    page = client.get("/problems").text
    assert "OCR isn't set up yet" in page and "pipx inject book-searchie ocrmypdf" in page
    assert "Herbalism/Scanned.pdf" in page and "OCR this book" not in page


def test_ocr_api_needs_header(client):
    assert client.post("/api/ocr", json={}).status_code == 403
    assert client.post("/api/ocr/cancel", json={}).status_code == 403


def test_ocr_api_validates(client, config, db, library):
    assert client.post("/api/ocr", json={}, headers=H).status_code == 400  # nothing scanned
    make_pdf(library / "Herbalism" / "Scanned.pdf", ["", ""])
    run_index(config, db)
    res = client.post("/api/ocr", json={"language": "eng; rm -rf /"}, headers=H)
    assert res.status_code == 400


def test_ocr_api_runs_job(client, config, db, library, monkeypatch):
    make_pdf(library / "Herbalism" / "Scanned.pdf", ["", ""])
    run_index(config, db)
    started = {}

    def fake_start(self, rels, language="eng"):
        started.update(rels=rels, language=language)

    monkeypatch.setattr("book_searchie.web.jobs.OcrJob.start", fake_start)
    res = client.post("/api/ocr", json={"ids": None, "language": "eng+fra"}, headers=H)
    assert res.status_code == 200
    assert started == {"rels": ["Herbalism/Scanned.pdf"], "language": "eng+fra"}


def test_ocr_job_end_to_end(config, db, library, monkeypatch):
    """Run the real OcrJob, whose subprocess uses a stand-in for OCRmyPDF."""
    import sys
    import time

    from book_searchie.web.jobs import OcrJob

    make_pdf(library / "Herbalism" / "Scanned.pdf", ["", ""])
    run_index(config, db)
    cfg = library.parent / "book-searchie.toml"
    cfg.write_text(
        f'[library]\nroots = ["{library.as_posix()}"]\n[index]\npath = "{config.index_path.as_posix()}"\n',
        encoding="utf-8",
    )
    config.source = cfg
    # The child process imports this module and swaps in a fake ocr_pdf before running the CLI.
    shim = library.parent / "shim.py"
    shim.write_text(
        "import sys, runpy, pymupdf\n"
        "from book_searchie import ocr\n"
        "def fake(src, dest, language, **kw):\n"
        "    cb = kw.get('on_pages')\n"
        "    dest.parent.mkdir(parents=True, exist_ok=True)\n"
        "    doc = pymupdf.open(); p = doc.new_page(); p.insert_text((50, 50), 'Hawthorn berries ' * 5); doc.save(dest)\n"
        "    if cb: cb('OCR', 1, 1)\n"
        "ocr.ocr_pdf = fake\n"
        "ocr.check_available = lambda: None\n"
        "sys.argv = ['book-searchie'] + sys.argv[1:]\n"
        "from book_searchie.cli import main\n"
        "sys.exit(main())\n",
        encoding="utf-8",
    )
    real_popen = __import__("subprocess").Popen

    def popen(cmd, **kw):
        assert cmd[:3] == [sys.executable, "-m", "book_searchie"]
        return real_popen([sys.executable, str(shim), *cmd[3:]], **kw)

    monkeypatch.setattr("book_searchie.web.jobs.subprocess.Popen", popen)
    job = OcrJob(config)
    job.start(["Herbalism/Scanned.pdf"])
    for _ in range(200):
        if not job.status()["running"]:
            break
        time.sleep(0.1)
    s = job.status()
    assert s["finished"] and s["done"] == ["Herbalism/Scanned.pdf"] and not s["failed"], repr(s)
    assert db.conn.execute("SELECT ocr FROM files WHERE rel = 'Herbalism/Scanned.pdf'").fetchone()[0] == 1


def test_epub_words_split_into_pieces_are_matched():
    # Some EPUBs converted from PDFs split words for spacing; the index joins the pieces.
    terms = query_terms("nettle")
    html, marks = _sanitise('<p><span>STINGING </span>N<span class="x">ETTL</span><span>E</span> and nettle</p>'
                            '<p>net</p><p>tle</p>', terms)
    assert marks == 2
    assert html == ('<p><span>STINGING </span><mark id="m0" data-m="0">N</mark><span><mark data-m="0">ETTL</mark>'
                    '</span><span><mark data-m="0">E</mark></span> and <mark id="m1">nettle</mark></p>'
                    '<p>net</p><p>tle</p>')  # paragraphs aren't joined, as in the index


def test_epub_matches_counted_across_blocks():
    terms = query_terms("x")
    html, marks = _sanitise("<div>x<p>x</p>x<br/>x</div>", terms)
    assert marks == 4 and [f'id="m{n}"' in html for n in range(4)] == [True] * 4


def test_epub_images_keep_their_size():
    # So the picture's room is saved before it loads, and the text doesn't jump.
    html, _ = _sanitise('<img src="a.png" width="1610" height="1923px"/><img src="b.png" width="50%" height="x"/>', [])
    assert html == ('<img src="a.png" alt="" width="1610" height="1923" loading="lazy">'
                    '<img src="b.png" alt="" loading="lazy">')
