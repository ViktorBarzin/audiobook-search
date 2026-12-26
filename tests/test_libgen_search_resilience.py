"""Tests for libgen SEARCH resilience — the transient-failure path.

Measured live on 2026-08-16: `LibGenScraper.search("dune")` returned 25 results
seven times out of eight, and an empty list the eighth. libgen.li itself was
healthy throughout, so this is a connection-level blip, not a slow or blocked
mirror. A dropped connection is therefore retried, and the log names the
exception type, because these httpx errors stringify to "".

Measured from the cluster on 2026-12-26: the web search for "piranesi" returned
no libgen rows while libgen.li had 25. The scraper checked each mirror's home
page with a 5 s timeout before searching; libgen.li's home page missed it under
load, and every other mirror in the list was dead, so it logged "No LibGen
mirrors available" and never searched. libgen.li searches mostly answer in under
a second but one took 39 s, so the search now goes straight to libgen.li with a
45 s timeout, and an outage raises SourceUnavailable instead of looking like
"no such book".
"""

import logging

import httpx
import pytest

from backend.goodreads.sources import SourceUnavailable
from backend import libgen
from backend.libgen import LibGenScraper

# Mirrors the live libgen.li table shape verified 2026-08-16: class
# "table table-striped", 9 columns, md5 carried in the last one.
ROW = (
    "<tr>"
    "<td>Dune</td><td>Frank Herbert</td><td>Ace</td><td>1965</td>"
    "<td>English</td><td>412</td><td>1 MB</td><td>epub</td>"
    '<td><a href="ads.php?md5=b8eef1eb09cab009626eb5eebb0223f4">GET</a></td>'
    "</tr>"
)
HEADER = "<tr><th>Title</th><th>Author</th><th>Publisher</th><th>Year</th><th>Lang</th><th>Pages</th><th>Size</th><th>Ext</th><th>Mirrors</th></tr>"
RESULTS_HTML = f'<html><body><table class="table table-striped">{HEADER}{ROW}</table></body></html>'
EMPTY_HTML = f'<html><body><table class="table table-striped">{HEADER}</table></body></html>'


SEARCH_PATH = "/index.php"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    monkeypatch.setattr(libgen, "RETRY_BACKOFF_SECONDS", 0)


def _scraper(handler):
    s = LibGenScraper()
    s.client = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 follow_redirects=True)
    return s


class _Blip(httpx.ReadError):
    """A connection error whose str() is empty — what libgen.li actually threw.

    Reproducing the empty message matters: it is the reason the existing log
    line is unreadable, so a test that raises an exception WITH a message would
    pass while the real failure stayed undiagnosable.
    """

    def __init__(self):
        super().__init__("")


# --- retry ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_search_retries_a_transient_failure():
    """One dropped connection must not cost the whole search."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _Blip()
        return httpx.Response(200, text=RESULTS_HTML)

    results = await _scraper(handler).search("dune")

    assert len(results) == 1, "a single transient blip should be retried, not returned as 0 results"
    assert results[0].title == "Dune"
    assert calls["n"] >= 2, "expected a retry after the first failure"


@pytest.mark.asyncio
async def test_search_gives_up_after_bounded_retries():
    """Retries must be bounded, and running out of them is an outage."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise _Blip()

    with pytest.raises(SourceUnavailable):
        await _scraper(handler).search("dune")

    assert calls["n"] <= 3, f"unbounded retry loop: {calls['n']} attempts"


# --- no home-page gate ---------------------------------------------------

@pytest.mark.asyncio
async def test_a_slow_home_page_does_not_stop_the_search():
    """The live failure of 2026-12-26: the home page timed out, the search did not."""
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path != SEARCH_PATH:
            raise httpx.ReadTimeout("home page too slow")
        return httpx.Response(200, text=RESULTS_HTML)

    results = await _scraper(handler).search("piranesi")

    assert len(results) == 1, "the search itself answered, so its rows must come back"
    assert set(paths) == {SEARCH_PATH}, f"nothing but the search should be asked: {paths}"


@pytest.mark.asyncio
async def test_the_search_goes_to_libgen_li():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200, text=RESULTS_HTML)

    await _scraper(handler).search("dune")

    assert hosts == ["libgen.li"]


# --- an outage is not an empty answer --------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["search", "search_candidates"])
async def test_a_search_that_times_out_raises_source_unavailable(method):
    """A timeout must not read as "no such book": the pipeline would spend the
    book's one attempt on it."""
    def handler(request):
        raise httpx.ReadTimeout("libgen is slow")

    with pytest.raises(SourceUnavailable):
        await getattr(_scraper(handler), method)("piranesi")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["search", "search_candidates"])
async def test_a_server_error_raises_source_unavailable(method):
    def handler(request):
        return httpx.Response(503, text="overloaded")

    with pytest.raises(SourceUnavailable):
        await getattr(_scraper(handler), method)("piranesi")


def test_the_search_waits_long_enough_for_a_slow_libgen():
    """One search took 39 s on 2026-12-26 while others answered in under 1 s."""
    assert LibGenScraper.SEARCH_TIMEOUT >= 40


# --- an empty result set is not a failure ---------------------------------

@pytest.mark.asyncio
async def test_no_matches_is_not_retried_as_an_error():
    """A genuine 'no such book' must return [] promptly, not burn retries."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, text=EMPTY_HTML)

    results = await _scraper(handler).search("no-such-book-xyzzy")

    assert results == []
    assert calls["n"] == 1, "an empty-but-valid page is an answer, not a failure to retry"


# --- diagnosability -------------------------------------------------------

@pytest.mark.asyncio
async def test_failure_log_names_the_exception_type(caplog):
    """`LibGen search failed:` with nothing after it is not a usable log line."""
    def handler(request):
        raise _Blip()

    with caplog.at_level(logging.WARNING, logger="backend.libgen"):
        with pytest.raises(SourceUnavailable):
            await _scraper(handler).search("dune")

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "ReadError" in logged or "_Blip" in logged, (
        f"log must name the exception type when str(e) is empty; got: {logged!r}"
    )
