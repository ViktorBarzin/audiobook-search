"""OceanofPDF: parsing its pages, getting past FlareSolverr, and the file.

The search fixture is a live page fetched through FlareSolverr on 2026-12-26,
trimmed to its result list. The book page and the Fetching_Resource answer are
shaped after the live pages recorded that day: FlareSolverr could not get past
the challenge on them when these tests were written.
"""

import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from backend import oceanofpdf
from backend.goodreads.sources import SourceUnavailable
from backend.oceanofpdf import OceanOfPDF

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH = (FIXTURES / "oceanofpdf_search_piranesi.html").read_text()
BOOK = (FIXTURES / "oceanofpdf_book_piranesi.html").read_text()
FETCHED = (FIXTURES / "oceanofpdf_fetching_resource.html").read_text()

PIRANESI = "https://oceanofpdf.com/authors/susanna-clarke/pdf-epub-piranesi-download-85471341683/"
FILE_URL = ("https://fs5.oceanofpdf.com/OceanofPDF.com/Piranesi_-_Susanna_Clarke.epub"
            "?md5=BNbAqfVdemE2OgpEKOKN0A&expires=1800873869")


def epub(title: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf",
                   '<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata>'
                   f"<dc:title>{title}</dc:title><dc:creator>Susanna Clarke</dc:creator>"
                   "</metadata></package>")
        z.writestr("OEBPS/text.xhtml", "x" * 20_000)
    return out.getvalue()


# --- the search page ----------------------------------------------------------


def test_the_search_page_lists_each_book_once():
    books = oceanofpdf.parse_search(SEARCH)

    assert [b.url for b in books] == [
        PIRANESI,
        "https://oceanofpdf.com/authors/luigi-ficacci/pdf-piranesi-the-etchings-download/",
        "https://oceanofpdf.com/authors/giovanni-battista-piranesi/"
        "pdf-epub-the-prisons-le-carceri-the-complete-first-and-second-states-download/",
    ], "the #more-NNN links name the same books again"


def test_a_result_carries_title_author_formats_and_language():
    piranesi, etchings, _ = oceanofpdf.parse_search(SEARCH)

    assert (piranesi.title, piranesi.author) == ("Piranesi", "Susanna Clarke")
    assert piranesi.formats == ("epub", "pdf") and piranesi.best_format == "epub"
    assert piranesi.language is None, "this result states no language"
    assert etchings.formats == ("pdf",) and etchings.best_format == "pdf"
    assert etchings.language == "English"


def test_a_book_id_is_a_stable_md5_of_its_page():
    first = oceanofpdf.book_id(PIRANESI)
    assert len(first) == 32 and int(first, 16) >= 0
    assert oceanofpdf.book_id(PIRANESI + "#more-375842") == first
    assert oceanofpdf.book_id(PIRANESI.rstrip("/")) == first


@pytest.mark.parametrize("url, ok", [
    (PIRANESI, True),
    ("https://oceanofpdf.com/donate-us/", False),
    ("https://evil.example/authors/a/b/", False),
    ("http://oceanofpdf.com/authors/susanna-clarke/pdf-epub-piranesi-download/", False),
    ("https://oceanofpdf.com.evil.example/authors/a/b/", False),
])
def test_only_a_book_page_on_oceanofpdf_counts(url, ok):
    assert oceanofpdf.is_book_url(url) is ok


# --- the book page and the file link ------------------------------------------


def test_the_book_page_offers_its_forms_epub_first():
    forms, language = oceanofpdf.parse_book_page(BOOK)

    assert [(f.server, f.filename) for f in forms] == [
        ("srv3", "Piranesi_-_Susanna_Clarke.epub"),
        ("srv3", "Piranesi_-_Susanna_Clarke.pdf"),
    ]
    assert language == "English"


def test_the_file_link_is_read_out_of_the_escaped_script():
    assert oceanofpdf.file_url_from(FETCHED) == FILE_URL


def test_an_answer_with_no_file_link_gives_none():
    assert oceanofpdf.file_url_from("<html>ads only</html>") is None


@pytest.mark.parametrize("data, ext, ok", [
    (b"PK\x03\x04" + b"x" * 20_000, "epub", True),
    (b"%PDF-1.7" + b"x" * 20_000, "pdf", True),
    (b"<!DOCTYPE html>" + b"x" * 20_000, "epub", False),
    (b"PK\x03\x04" + b"x" * 100, "epub", False),
    (b"%PDF-1.7" + b"x" * 20_000, "epub", False),
])
def test_a_file_is_checked_before_import(data, ext, ok):
    assert oceanofpdf.looks_like(data, ext) is ok


@pytest.mark.parametrize("name, clean", [
    ("Piranesi_-_Susanna_Clarke.epub", "Piranesi - Susanna Clarke.epub"),
    ("OceanofPDF.com_Piranesi_-_Susanna_Clarke.epub", "Piranesi - Susanna Clarke.epub"),
    ("_OceanofPDF.com_Piranesi.PDF", "Piranesi.pdf"),
])
def test_the_site_name_leaves_the_filename(name, clean):
    assert oceanofpdf.clean_filename(name) == clean


def test_the_site_name_leaves_the_epub_title():
    fixed = oceanofpdf.unbrand_epub(epub("Piranesi - OceanofPDF.com"))

    with zipfile.ZipFile(io.BytesIO(fixed)) as z:
        assert "<dc:title>Piranesi</dc:title>" in z.read("OEBPS/content.opf").decode()
        assert z.namelist()[0] == "mimetype"


def test_a_clean_epub_is_left_byte_for_byte():
    data = epub("Piranesi")
    assert oceanofpdf.unbrand_epub(data) is data


# --- FlareSolverr ---------------------------------------------------------------


def solved(html: str, cookies=None):
    return {"status": "ok", "message": "Challenge solved!", "solution": {
        "status": 200, "response": html, "cookies": cookies or []}}


def scraper(answer) -> tuple[OceanOfPDF, list[dict]]:
    """A scraper whose FlareSolverr answers with answer(payload)."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        result = answer(payload)
        if isinstance(result, Exception):
            raise result
        return httpx.Response(200 if result.get("status") == "ok" else 500, json=result)

    s = OceanOfPDF("http://flaresolverr.test")
    s.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return s, sent


async def test_search_candidates_are_pipeline_candidates():
    s, sent = scraper(lambda p: solved(SEARCH))

    found = await s.search_candidates("piranesi")

    assert sent[0]["cmd"] == "request.get"
    assert sent[0]["url"] == "https://oceanofpdf.com/?s=piranesi"
    first = found[0]
    assert (first.md5, first.url, first.source) == (oceanofpdf.book_id(PIRANESI), PIRANESI, "oceanofpdf")
    assert (first.title, first.author, first.ext) == ("Piranesi", "Susanna Clarke", "epub")
    assert await s.search_by_isbn("9781526622426") == []


async def test_the_web_search_names_the_source():
    s, _ = scraper(lambda p: solved(SEARCH))

    [first, *_] = await s.search("piranesi")

    assert first.source == "oceanofpdf" and first.content_type == "ebook"
    assert s.get_detail(first.id.split(":", 1)[1]).magnet_url == PIRANESI


@pytest.mark.parametrize("answer", [
    httpx.ConnectError("connection refused"),
    httpx.ReadTimeout("FlareSolverr took too long"),
    {"status": "error", "message": "Error: Error solving the challenge. Timeout after 90.0 seconds."},
    {"status": "ok", "solution": {"status": 403, "response": "blocked"}},
])
async def test_an_outage_raises_source_unavailable(answer):
    """FlareSolverr down, the challenge not solved, or the site refusing: an
    outage, so the pipeline defers instead of recording a miss."""
    s, _ = scraper(lambda p: answer)

    with pytest.raises(SourceUnavailable):
        await s.search_candidates("piranesi")


async def test_the_clearance_cookie_goes_along_with_the_next_page():
    s, sent = scraper(lambda p: solved(SEARCH, cookies=[
        {"name": "cf_clearance", "value": "abc", "domain": ".oceanofpdf.com"}]))

    await s.find("piranesi")
    await s.find("piranesi")

    assert "cookies" not in sent[0]
    assert sent[1]["cookies"] == [{"name": "cf_clearance", "value": "abc"}]


# --- the whole download -----------------------------------------------------------


POSTED: list[str] = []


def site(payload):
    if payload["cmd"] == "request.post":
        assert payload["url"] == "https://oceanofpdf.com/Fetching_Resource.php"
        POSTED.append(payload["postData"])
        return solved(FETCHED)
    assert payload["url"] == PIRANESI
    return solved(BOOK)


async def test_a_download_fetches_the_epub_through_the_file_host(monkeypatch):
    POSTED.clear()
    s, _ = scraper(site)
    asked = []

    async def get_file(url):
        asked.append(url)
        return epub("Piranesi - OceanofPDF.com")

    monkeypatch.setattr(s, "_get_file", get_file)

    data, filename = await s.download(PIRANESI)

    assert POSTED == ["id=srv3&filename=Piranesi_-_Susanna_Clarke.epub"]
    assert asked == [FILE_URL], "the \\u0026 in the script is an &"
    assert filename == "Piranesi - Susanna Clarke.epub"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert "<dc:title>Piranesi</dc:title>" in z.read("OEBPS/content.opf").decode()


async def test_a_challenge_page_in_place_of_the_file_is_no_book(monkeypatch):
    """The EPUB is tried first, then the PDF; neither is a book here."""
    POSTED.clear()
    s, _ = scraper(site)

    async def get_file(url):
        return b"<!DOCTYPE html><title>Just a moment...</title>" + b" " * 20_000

    monkeypatch.setattr(s, "_get_file", get_file)

    assert await s.download(PIRANESI) == (None, None)
    assert [p.rsplit(".", 1)[1] for p in POSTED] == ["epub", "pdf"]


async def test_a_page_with_no_form_is_no_book():
    s, _ = scraper(lambda p: solved("<html><body>No forms here</body></html>"))

    assert await s.download(PIRANESI) == (None, None)


async def test_a_download_refuses_a_url_off_the_site():
    s, sent = scraper(site)

    with pytest.raises(ValueError):
        await s.download("https://evil.example/authors/a/b/")
    assert sent == []
