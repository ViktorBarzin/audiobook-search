"""Orchestration tests: seeding, one-shot semantics, and the download gate."""

from datetime import datetime, timezone

import pytest

from backend.goodreads.matcher import Candidate, ShelfItem
from backend.goodreads.store import MemorySeenStore
from backend.goodreads.sync import MAX_ATTEMPTS, GoodreadsSync, Outcome


def shelf_item(book_id, title="Strange Houses", author="Uketsu", isbn="006343315X"):
    return ShelfItem(
        book_id=book_id, title=title, author=author, isbn=isbn,
        added_at=datetime(2026, 8, 15, tzinfo=timezone.utc),
    )


def candidate(title="Strange Houses", author="Uketsu", md5="a" * 32):
    return Candidate(md5=md5, title=title, author=author, ext="epub",
                     language="English", size_bytes=900_000, source="libgen")


class FakeSource:
    def __init__(self, candidates=None):
        self.candidates = candidates if candidates is not None else []
        self.isbn_calls, self.text_calls = [], []

    async def search_by_isbn(self, isbn):
        self.isbn_calls.append(isbn)
        return []

    async def search_candidates(self, query):
        self.text_calls.append(query)
        return list(self.candidates)


class FakeIngest:
    def __init__(self, result=None):
        self.calls = []
        self.sources = []
        self.result = result or {"status": "ok", "book_id": 501}

    async def __call__(self, *, md5, title, author, details=None, source="libgen", url=None):
        self.calls.append(md5)
        self.sources.append((source, url))
        return dict(self.result)


class FakeNotifier:
    def __init__(self):
        self.messages = []

    async def __call__(self, text):
        self.messages.append(text)


def build(items, candidates=None, downloads_enabled=True, store=None, ingest=None):
    source = FakeSource(candidates)
    ingest = ingest or FakeIngest()
    notifier = FakeNotifier()
    sync = GoodreadsSync(
        source=source,
        ingest=ingest,
        store=store or MemorySeenStore(),
        notify=notifier,
        downloads_enabled=downloads_enabled,
    )
    return sync, source, ingest, notifier, items


# --------------------------------------------------------------------------- #
# Seeding                                                                      #
# --------------------------------------------------------------------------- #

async def test_first_run_seeds_without_downloading():
    """576 books already on her shelf must not trigger 576 downloads."""
    items = [shelf_item(str(i)) for i in range(5)]
    sync, source, ingest, notifier, _ = build(items, [candidate()])

    processed = await sync.process(items)

    assert ingest.calls == []
    assert source.text_calls == []
    assert all(sync.store.outcome(i.book_id) == Outcome.SEEDED for i in items)
    assert processed.seeded == 5


async def test_second_run_downloads_only_genuinely_new_items():
    items = [shelf_item("1"), shelf_item("2")]
    sync, source, ingest, notifier, _ = build(items, [candidate()])
    await sync.process(items)          # seeding run

    new_item = shelf_item("3", title="Neuromancer", author="William Gibson", isbn=None)
    source.candidates = [candidate(title="Neuromancer", author="William Gibson")]
    result = await sync.process(items + [new_item])

    assert ingest.calls == ["a" * 32]
    assert result.downloaded == 1
    assert sync.store.outcome("3") == Outcome.DOWNLOADED


# --------------------------------------------------------------------------- #
# One-shot semantics                                                           #
# --------------------------------------------------------------------------- #

async def test_a_missed_book_is_never_retried():
    """A miss is recorded and not searched again.

    An empty libgen answer takes MAX_ATTEMPTS cycles to become final, because
    libgen serves the same empty page for a blip as for a real absence.
    """
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("9", title="May We Feed the King", author="Rebecca Perry")
    sync, source, ingest, _, _ = build([item], candidates=[], store=store)

    for _ in range(MAX_ATTEMPTS):
        await sync.process([item])
    assert sync.store.outcome("9") == Outcome.NOT_FOUND
    calls_after_first_attempt = len(source.text_calls)

    await sync.process([item])
    assert len(source.text_calls) == calls_after_first_attempt, (
        "a recorded miss must never be searched again"
    )


async def test_placeholder_titles_are_skipped_without_searching():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("7", title="Untitled (A Court of Thorns and Roses, #6)",
                      author="Sarah J. Maas", isbn=None)
    sync, source, ingest, _, _ = build([item], store=store)

    await sync.process([item])

    assert source.text_calls == []
    assert source.isbn_calls == []
    assert ingest.calls == []
    assert sync.store.outcome("7") == Outcome.SKIPPED


async def test_duplicate_reported_by_ingest_is_recorded_as_owned():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("11")
    ingest = FakeIngest({"status": "duplicate", "message": "already in Calibre"})
    sync, *_ = build([item], [candidate()], store=store, ingest=ingest)

    await sync.process([item])

    assert sync.store.outcome("11") == Outcome.OWNED


# --------------------------------------------------------------------------- #
# The download gate                                                            #
# --------------------------------------------------------------------------- #

async def test_gate_disabled_matches_but_never_downloads():
    """The validation gate: matching runs and is reported, downloads do not."""
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("21")
    sync, source, ingest, notifier, _ = build(
        [item], [candidate()], downloads_enabled=False, store=store,
    )

    result = await sync.process([item])

    assert ingest.calls == []
    assert result.would_download == 1
    assert sync.store.outcome("21") is None, "a dry run must not consume the one attempt"
    assert "21" not in sync.store.known_ids(), "and must not leave the book claimed"
    assert any("would download" in m.lower() for m in notifier.messages)


# --------------------------------------------------------------------------- #
# Reporting                                                                    #
# --------------------------------------------------------------------------- #

async def test_quiet_cycle_says_nothing():
    store = MemorySeenStore()
    store.mark_seeded(["1"])
    sync, _, _, notifier, _ = build([shelf_item("1")], store=store)

    await sync.process([shelf_item("1")])

    assert notifier.messages == []


async def test_reports_success_and_miss_once_each():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    found = shelf_item("31", title="Strange Houses", author="Uketsu")
    missing = shelf_item("32", title="May We Feed the King", author="Rebecca Perry")

    class SelectiveSource(FakeSource):
        async def search_candidates(self, query):
            self.text_calls.append(query)
            return [candidate()] if "Strange" in query else []

    sync = GoodreadsSync(
        source=SelectiveSource(), ingest=FakeIngest(), store=store,
        notify=(notifier := FakeNotifier()), downloads_enabled=True,
    )
    for _ in range(MAX_ATTEMPTS):
        await sync.process([found, missing])

    assert len(notifier.messages) == 2
    assert any("Strange Houses" in m for m in notifier.messages)
    assert any("May We Feed the King" in m for m in notifier.messages)


async def test_first_ingest_failure_defers_quietly():
    """A one-off failure is not news, and must not spend the book's attempt."""
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("41")

    class FailingIngest(FakeIngest):
        async def __call__(self, **kwargs):
            raise RuntimeError("libgen returned 503")

    sync, _, _, notifier, _ = build(
        [item], [candidate()], store=store, ingest=FailingIngest(),
    )
    await sync.process([item])

    assert sync.store.outcome("41") != Outcome.ERROR
    assert "41" not in sync.store.known_ids()
    assert notifier.messages == [], "no Slack line until we actually give up"


# --------------------------------------------------------------------------- #
# Transient source failures                                                    #
#                                                                              #
# One attempt per book is about giving up on books that genuinely aren't out    #
# there. A libgen timeout is not that, and must not consume the one attempt --  #
# the first replay lost The Tokyo Zodiac Murders exactly this way, even though  #
# libgen had an English epub of it.                                            #
# --------------------------------------------------------------------------- #

async def test_source_outage_does_not_consume_the_attempt():
    from backend.goodreads.sources import SourceUnavailable

    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("51", title="The Tokyo Zodiac Murders", author="Soji Shimada")

    class FlakySource(FakeSource):
        def __init__(self):
            super().__init__()
            self.fail = True

        async def search_by_isbn(self, isbn):
            self.isbn_calls.append(isbn)
            if self.fail:
                raise SourceUnavailable("libgen timed out")
            return [candidate(title="The Tokyo Zodiac Murders", author="Soji Shimada")]

        async def search_candidates(self, query):
            self.text_calls.append(query)
            if self.fail:
                raise SourceUnavailable("libgen timed out")
            return []

    source = FlakySource()
    sync = GoodreadsSync(source=source, ingest=(ingest := FakeIngest()), store=store,
                         notify=FakeNotifier(), downloads_enabled=True)

    await sync.process([item])
    assert sync.store.outcome("51") != Outcome.NOT_FOUND, "an outage is not an absence"
    assert "51" not in sync.store.known_ids(), "the book must stay retryable"
    assert ingest.calls == []

    source.fail = False
    await sync.process([item])
    assert sync.store.outcome("51") == Outcome.DOWNLOADED, "retried once the source is back"


# --------------------------------------------------------------------------- #
# Transient ingest failures are retried, but not forever                       #
#                                                                              #
# Live 2026-08-16: libgen closed the connection mid-download (788696 of 1176897 #
# bytes). The book was recorded as a terminal error and so was abandoned for    #
# good — the same mistake as treating a search timeout as "not out there".      #
# Infrastructure failures now defer and are retried a bounded number of times.  #
# --------------------------------------------------------------------------- #

class FlakyIngest(FakeIngest):
    def __init__(self, fail_times):
        super().__init__()
        self.fail_times = fail_times
        self.attempts = 0

    async def __call__(self, **kwargs):
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise RuntimeError("HTTP 502: download failed")
        return dict(self.result)


async def test_a_failed_download_is_retried_on_the_next_cycle():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("61")
    ingest = FlakyIngest(fail_times=1)
    sync, *_ = build([item], [candidate()], store=store, ingest=ingest)

    await sync.process([item])
    assert sync.store.outcome("61") != Outcome.DOWNLOADED
    assert "61" not in sync.store.known_ids(), "a deferred book must stay retryable"

    await sync.process([item])
    assert sync.store.outcome("61") == Outcome.DOWNLOADED
    assert ingest.attempts == 2


async def test_repeated_failures_eventually_give_up():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("62")
    ingest = FlakyIngest(fail_times=99)
    sync, _, _, notifier, _ = build([item], [candidate()], store=store, ingest=ingest)

    for _ in range(MAX_ATTEMPTS + 3):
        await sync.process([item])

    assert sync.store.outcome("62") == Outcome.ERROR
    assert "62" in sync.store.known_ids(), "a book we gave up on must not be retried"
    assert ingest.attempts == MAX_ATTEMPTS, "must stop hammering the source"
    [gave_up] = [m for m in notifier.messages if "Gave up" in m]
    assert "https://libgen.li/index.php?req=" in gave_up, "the line hands Viktor a search to open"


# --------------------------------------------------------------------------- #
# OceanofPDF is a fallback, not a parallel source                              #
#                                                                              #
# Every page costs a Cloudflare challenge through FlareSolverr, about 15 s at   #
# best. Asking it only for the books libgen could not confidently match is     #
# both where it adds value and the lightest way to use it.                     #
# --------------------------------------------------------------------------- #

async def test_fallback_is_not_consulted_when_the_primary_matches():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("71")
    primary = FakeSource([candidate()])
    fallback = FakeSource([candidate(md5="f" * 32)])

    sync = GoodreadsSync(source=primary, ingest=FakeIngest(), store=store,
                         notify=FakeNotifier(), downloads_enabled=True,
                         fallback_source=fallback)
    await sync.process([item])

    assert fallback.text_calls == [], "libgen matched, so the fallback must not be asked"
    assert sync.store.outcome("71") == Outcome.DOWNLOADED


async def test_fallback_is_consulted_when_the_primary_finds_nothing():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("72", title="The Tokyo Zodiac Murders", author="Soji Shimada")
    primary = FakeSource([])
    fallback = FakeSource([candidate(title="The Tokyo Zodiac Murders", author="Soji Shimada",
                                     md5="f" * 32)])

    sync = GoodreadsSync(source=primary, ingest=(ingest := FakeIngest()), store=store,
                         notify=FakeNotifier(), downloads_enabled=True,
                         fallback_source=fallback)
    await sync.process([item])

    assert fallback.text_calls, "libgen missed, so the fallback should be tried"
    assert ingest.calls == ["f" * 32]
    assert sync.store.outcome("72") == Outcome.DOWNLOADED


async def test_a_fallback_file_reaches_the_ingest_with_its_source_and_url():
    """OceanofPDF serves files by page URL, not by md5, so the ingest needs both."""
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("74", title="Piranesi", author="Susanna Clarke")
    url = "https://oceanofpdf.com/authors/susanna-clarke/pdf-epub-piranesi-download-85471341683/"
    offered = Candidate(md5="e" * 32, title="Piranesi", author="Susanna Clarke", ext="epub",
                        language=None, size_bytes=None, source="oceanofpdf", url=url)

    sync = GoodreadsSync(source=FakeSource([]), ingest=(ingest := FakeIngest()), store=store,
                         notify=FakeNotifier(), downloads_enabled=True,
                         fallback_source=FakeSource([offered]))
    await sync.process([item])

    assert ingest.sources == [("oceanofpdf", url)]
    assert sync.store.outcome("74") == Outcome.DOWNLOADED


async def test_an_unavailable_fallback_leaves_the_primary_result_alone():
    """A fallback stuck behind its challenge must never change the outcome."""
    from backend.goodreads.sources import SourceUnavailable

    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("73", title="May We Feed the King", author="Rebecca Perry")

    class Blocked(FakeSource):
        async def search_candidates(self, query):
            raise SourceUnavailable("captcha again")

    sync = GoodreadsSync(source=FakeSource([]), ingest=FakeIngest(), store=store,
                         notify=FakeNotifier(), downloads_enabled=True,
                         fallback_source=Blocked())
    for _ in range(MAX_ATTEMPTS):
        await sync.process([item])

    assert sync.store.outcome("73") == Outcome.NOT_FOUND


# --------------------------------------------------------------------------- #
# libgen down: a confident fallback match still downloads                      #
#                                                                              #
# libgen.li refused every connection on 2026-12-26, so every book was deferred #
# without OceanofPDF ever being asked, although it had them.                  #
# --------------------------------------------------------------------------- #

class DownSource(FakeSource):
    async def search_by_isbn(self, isbn):
        from backend.goodreads.sources import SourceUnavailable
        raise SourceUnavailable("libgen unreachable")

    async def search_candidates(self, query):
        from backend.goodreads.sources import SourceUnavailable
        raise SourceUnavailable("libgen unreachable")


async def test_a_libgen_outage_falls_through_to_a_confident_fallback_match():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("81", title="Piranesi", author="Susanna Clarke", isbn=None)
    fallback = FakeSource([candidate(title="Piranesi", author="Susanna Clarke", md5="f" * 32)])

    sync = GoodreadsSync(source=DownSource(), ingest=(ingest := FakeIngest()), store=store,
                         notify=FakeNotifier(), downloads_enabled=True,
                         fallback_source=fallback)
    await sync.process([item])

    assert ingest.calls == ["f" * 32]
    assert sync.store.outcome("81") == Outcome.DOWNLOADED


async def test_a_libgen_outage_without_a_fallback_match_still_waits_for_libgen():
    store = MemorySeenStore()
    store.mark_seeded(["0"])
    item = shelf_item("82", title="Piranesi", author="Susanna Clarke", isbn=None)

    sync = GoodreadsSync(source=DownSource(), ingest=(ingest := FakeIngest()), store=store,
                         notify=(notifier := FakeNotifier()), downloads_enabled=True,
                         fallback_source=FakeSource([]))
    await sync.process([item])

    assert ingest.calls == []
    assert sync.store.outcome("82") == Outcome.PENDING, "deferred, not recorded as a miss"
    assert notifier.messages == []
