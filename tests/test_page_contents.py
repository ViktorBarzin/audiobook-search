"""The phone can send the book page it has open; the server reads it.

The shortcut is a dumb pipe, deliberately generous, so it never needs editing:
it posts the page Safari rendered, and every decision made from it lives here in
Python, where it can be changed and deployed without anyone touching a phone.
What the server needs off a libgen page is the md5, which every download link on
it carries.
"""

import pytest
from fastapi.testclient import TestClient

import backend.main as bs_main

MD5 = "5b6e6e722084ab2d8fdef68a30fe132b"

# Shaped after libgen.li's ads.php: the site's name as the <title>, and the
# book's md5 in its download links.
LIBGEN_PAGE = f"""
<html><head>
  <title>Library Genesis</title>
</head><body>
  <a href="get.php?md5={MD5}&key=ABC123">GET</a>
  <a href="/ads.php?md5={MD5}">Mirror</a>
</body></html>
"""


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(bs_main, "API_KEY", "test-key")

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(bs_main, "_process_download", noop)
    monkeypatch.setattr(bs_main, "_notify_slack", noop)
    monkeypatch.setattr(bs_main, "libgen_scraper", object())
    monkeypatch.setattr(bs_main, "_download_jobs", {})
    return TestClient(bs_main.app)


HDRS = {"X-Api-Key": "test-key"}


def test_an_oversized_page_is_ignored(client):
    """A phone could send anything; reading megabytes of it helps nobody."""
    r = client.post(
        "/api/download-url",
        json={"url": MD5, "title": "Some Book", "page": "x" * (bs_main.MAX_PAGE_BYTES + 1)},
        headers=HDRS,
    )

    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Some Book", "it still works, just without the page"


def test_no_page_still_works(client):
    """The existing shortcut sends no page and must keep working."""
    r = client.post(
        "/api/download-url",
        json={"url": MD5, "title": "Some Book"},
        headers=HDRS,
    )

    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Some Book"


# --- the page as a raw body -----------------------------------------------


def test_a_raw_body_is_the_page_when_no_url_is_sent(client):
    """What the generated shortcut sends: the page alone names the book."""
    r = client.post(
        "/api/download-url",
        content=LIBGEN_PAGE.encode(),
        headers={**HDRS, "Content-Type": "text/plain"},
    )

    assert r.status_code == 200, r.text
    job = bs_main._download_jobs[r.json()["job_id"]]
    assert job["md5"] == MD5, "the md5 was read off the page"


def test_a_raw_body_is_still_the_url_when_the_query_string_is_empty(client):
    """The oldest caller posts a bare md5 as the body. Do not break it."""
    r = client.post(
        "/api/download-url",
        content=MD5.encode(),
        headers={**HDRS, "Content-Type": "text/plain"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["job_id"]


def test_a_raw_body_that_is_not_a_page_is_ignored(client):
    r = client.post(
        f"/api/download-url?url={MD5}&title=Some%20Book",
        content=b"not a page",
        headers={**HDRS, "Content-Type": "text/plain"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Some Book"


def test_a_libgen_page_does_not_name_the_book_after_the_site(client):
    """A libgen ads.php page shared from Safari on the rig (2026-10-30) ended
    '✅ Library Genesis → Calibre': the share sheet offers the page's <title>,
    which is the site's name. The library names the book once it is imported."""
    r = client.post(
        "/api/download-url",
        content=LIBGEN_PAGE.encode(),
        headers={**HDRS, "Content-Type": "text/plain", "X-Book-Title": "Library Genesis"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Unknown"
