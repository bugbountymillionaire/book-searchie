import re
import subprocess
import sys

import pymupdf
import pytest

from book_searchie.extract import ExtractError, extract_epub, extract_pdf, normalize_text

from .conftest import make_epub, make_pdf


def test_normalize_text():
    assert normalize_text("ﬁne ﬂower") == "fine flower"
    assert normalize_text("medi-\ncine") == "medicine"
    assert normalize_text("Anglo-\nSaxon") == "Anglo-Saxon"
    assert normalize_text("soft­hyphen  and\n\nspaces here") == "softhyphen and spaces here"


def test_pdf_pages_and_labels(tmp_path):
    path = make_pdf(
        tmp_path / "b.pdf",
        ["Front matter. " * 5, "", "Chapter one text. " * 5],
        labels=[{"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
                {"startpage": 2, "prefix": "", "style": "D", "firstpagenum": 1}],
    )
    result = extract_pdf(path)
    assert result.units == 3
    assert [(s.seq, s.label) for s in result.sections] == [(0, "i"), (2, "1")]  # empty page skipped
    assert result.sections[1].text.startswith("Chapter one text. Chapter")
    assert not result.no_text


def test_pdf_with_unreadable_page_labels_uses_page_positions(tmp_path):
    # Two label rules for the same page make PyMuPDF's get_label() raise a TypeError.
    path = make_pdf(tmp_path / "b.pdf", ["First page text. " * 5, "Second page text. " * 5])
    doc = pymupdf.open(path)
    doc.xref_set_key(doc.pdf_catalog(), "PageLabels", "<</Nums[0<</S/D>>0<</S/r>>]>>")
    doc.saveIncr()
    doc.close()

    result = extract_pdf(path)
    assert [(s.seq, s.label) for s in result.sections] == [(0, "1"), (1, "2")]


def test_mupdf_repair_messages_are_not_printed(tmp_path):
    path = make_pdf(tmp_path / "b.pdf", ["Some text on the page. " * 5])
    # A dict key that isn't a name: MuPDF prints "syntax error: invalid key in dict" for it.
    data = path.read_bytes()
    path.write_bytes(re.sub(rb"/Type\s*/Page\b", b"/Type/Page/Junk<<12/Bar>>", data, count=1))
    # In a fresh process: PyMuPDF keeps the sys.stdout it was imported with, which under
    # pytest is pytest's own capture, so capsys/capfd wouldn't see its messages.
    code = (
        "import sys; from pathlib import Path\n"
        "from book_searchie.extract import ExtractError, extract_pdf\n"
        "try: extract_pdf(Path(sys.argv[1]))\n"
        "except ExtractError: pass\n"
    )
    run = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert "MuPDF" not in run.stdout + run.stderr


def test_pdf_without_text_is_flagged(tmp_path):
    result = extract_pdf(make_pdf(tmp_path / "scan.pdf", ["", "", ""]))
    assert result.no_text


def test_corrupt_pdf(tmp_path):
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"not a pdf")
    with pytest.raises(ExtractError):
        extract_pdf(path)


def test_epub_chapters(tmp_path):
    path = make_epub(tmp_path / "b.epub", [("One", "<p>Alpha &amp; beta</p><script>x()</script>"), ("Two", "<p>Gamma</p>")])
    result = extract_epub(path)
    assert result.units == 2
    first = result.sections[0]
    assert first.label == "TOC One"  # nav title preferred over heading
    assert first.href == "OEBPS/text/ch1.xhtml"
    assert first.text == "One Alpha & beta"  # no <title>, <style> or <script> text


def test_epub_falls_back_to_heading(tmp_path):
    result = extract_epub(make_epub(tmp_path / "b.epub", [("Heading", "<p>x</p>")], nav=False))
    assert result.sections[0].label == "Heading"


def test_epub_with_drm(tmp_path):
    enc = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
        ' xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
        '<enc:CipherData><enc:CipherReference URI="OEBPS/text/ch1.xhtml"/></enc:CipherData>'
        "</enc:EncryptedData></encryption>"
    )
    path = make_epub(tmp_path / "b.epub", [("One", "<p>x</p>")], extra={"META-INF/encryption.xml": enc})
    with pytest.raises(ExtractError, match="DRM"):
        extract_epub(path)


def test_not_an_epub(tmp_path):
    path = tmp_path / "bad.epub"
    path.write_bytes(b"nope")
    with pytest.raises(ExtractError):
        extract_epub(path)
