"""The web search asks libgen and OceanofPDF, and a stuck source cannot hold it."""

import asyncio

import pytest
from fastapi.testclient import TestClient

import backend.main as bs_main
from backend.models import AudiobookResult


def row(source: str, title: str) -> AudiobookResult:
    return AudiobookResult(id=f"{source}:{title}", title=title, url="https://x.test/",
                           source=source, content_type="ebook")


class Answers:
    def __init__(self, rows, delay=0.0):
        self.rows, self.delay = rows, delay

    async def search(self, query):
        await asyncio.sleep(self.delay)
        return self.rows


@pytest.fixture
def search(monkeypatch):
    async def no_covers(results, query):
        return None

    monkeypatch.setattr(bs_main, "scraper", Answers([]))
    monkeypatch.setattr(bs_main, "openlib_scraper", None)
    monkeypatch.setattr(bs_main, "_enrich_covers", no_covers)

    def run(libgen, ocean):
        monkeypatch.setattr(bs_main, "libgen_scraper", libgen)
        monkeypatch.setattr(bs_main, "oceanofpdf_scraper", ocean)
        r = TestClient(bs_main.app).get("/search", params={"q": "piranesi", "content_type": "ebook"})
        assert r.status_code == 200, r.text
        return [(b["source"], b["title"]) for b in r.json()]

    return run


def test_both_ebook_sources_answer_libgen_first(search):
    found = search(Answers([row("libgen", "Piranesi")]),
                   Answers([row("oceanofpdf", "Piranesi: The Etchings")]))

    assert found == [("libgen", "Piranesi"), ("oceanofpdf", "Piranesi: The Etchings")]


def test_a_stuck_oceanofpdf_does_not_hold_the_page(search, monkeypatch):
    monkeypatch.setattr(bs_main, "OCEANOFPDF_SEARCH_SECONDS", 0.05)

    found = search(Answers([row("libgen", "Piranesi")]),
                   Answers([row("oceanofpdf", "late")], delay=5))

    assert found == [("libgen", "Piranesi")]
