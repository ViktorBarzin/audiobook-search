"""A deferred book waits before its next attempt.

Live failure 2026-12-26: libgen was overloaded and the Claude check was down,
and retrying on every two-minute poll spent all three attempts of eight books
inside one hour, so each was given up while the outage was still on.
"""

from datetime import datetime, timezone

from backend.goodreads.matcher import ShelfItem
from backend.goodreads.store import RETRY_SPACING_SECONDS, MemorySeenStore


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def item():
    return ShelfItem(book_id="9", title="Peculiar Stars", author="Someone",
                     isbn=None, added_at=datetime(2026, 12, 1, tzinfo=timezone.utc))


def test_a_deferred_book_is_not_retried_on_the_next_poll():
    clock = Clock()
    store = MemorySeenStore(retry_spacing_s=RETRY_SPACING_SECONDS, clock=clock)
    store.claim(item())
    store.defer(item(), "SourceUnavailable: libgen unreachable")

    clock.now += 120
    assert "9" in store.known_ids(), "a poll two minutes later must leave it alone"

    clock.now += RETRY_SPACING_SECONDS
    assert "9" not in store.known_ids(), "after the spacing it is offered again"
