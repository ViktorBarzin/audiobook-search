"""Read a public Goodreads shelf through its bookshelf widget.

Goodreads retired shelf RSS (/review/list_rss/<id>) for every account on
2026-10-28, and shelf pages now need a sign-in. The public bookshelf widget
(/review/custom_widget/<id>) still answers without one: a JavaScript snippet
holding the shelf's newest 100 books, sorted by date added. Page one of the old
feed already held every new addition, so 100 is enough for polling.

The widget carries only the title, the author and a cover link whose file name
is the Goodreads book id, so items have no ISBN, description or year and are
matched on title and author. The public book page holds those, but Goodreads'
bot wall answers it with an empty 202 after a few requests (2026-12-26).
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass, field
from enum import Enum

import httpx

from backend.goodreads.matcher import ShelfItem

logger = logging.getLogger(__name__)

WIDGET_URL = "https://www.goodreads.com/review/custom_widget/{user_id}"
WIDGET_MAX_BOOKS = 100

# Wikimedia and Goodreads both prefer a descriptive agent over a spoofed browser.
USER_AGENT = "book-search/1.0 (https://viktorbarzin.me; me@viktorbarzin.me)"

# The widget's HTML sits inside a JavaScript string, so quotes and slashes are
# backslash-escaped; _unescape_js turns it back into plain HTML first.
_BOOK_SPLIT = "gr_custom_each_container_"
_COVER_ID_RE = re.compile(r"/books/\d+[a-z]/(\d+)\.")
_TITLE_RE = re.compile(r'<div class="gr_custom_title_\d+">\s*<a[^>]*>(.*?)</a>', re.S)
_AUTHOR_RE = re.compile(r'<div class="gr_custom_author_\d+">\s*by\s*<a[^>]*>(.*?)</a>', re.S)
_HEADER_SHELF_RE = re.compile(r'gr_custom_header_\d+">\s*<a[^>]*href="[^"]*[?&]shelf=([^&"]+)', re.S)



class FeedStatus(Enum):
    OK = "ok"
    NOT_MODIFIED = "not_modified"


class FeedError(RuntimeError):
    """The shelf could not be read, or did not describe the shelf we asked for."""


@dataclass
class FeedResult:
    status: FeedStatus
    items: list[ShelfItem] = field(default_factory=list)
    etag: str | None = None


_JS_ESCAPE_RE = re.compile(r"\\(.)", re.S)


def _unescape_js(text: str) -> str:
    """Undo JavaScript string escapes: \\n is a newline, \\x is x (\\', \\$, \\")."""
    return _JS_ESCAPE_RE.sub(lambda m: "\n" if m.group(1) == "n" else m.group(1), text)


def _plain_text(value: str) -> str:
    """Goodreads descriptions carry HTML, sometimes escaped; keep the words."""
    text = html.unescape(value or "")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_items(widget_js: str) -> list[ShelfItem]:
    """The books in a widget response, newest first."""
    items = []
    for block in _unescape_js(widget_js).split(_BOOK_SPLIT)[1:]:
        book_id = _COVER_ID_RE.search(block)
        title = _TITLE_RE.search(block)
        if not book_id or not title:
            continue
        author = _AUTHOR_RE.search(block)
        items.append(ShelfItem(
            book_id=book_id.group(1),
            title=_plain_text(title.group(1)),
            author=_plain_text(author.group(1)) if author else "",
            isbn=None,
            added_at=None,
        ))
    return items


def assert_shelf(widget_js: str, shelf: str) -> None:
    """Confirm the widget really describes the shelf we requested.

    The header links to the shelf it lists. An unknown slug must not pass as an
    empty or different shelf, or a typo would look like a page of new additions.
    """
    match = _HEADER_SHELF_RE.search(_unescape_js(widget_js))
    if not match:
        raise FeedError("widget has no shelf header")
    if match.group(1) != shelf:
        raise FeedError(f"unexpected shelf in widget: {match.group(1)!r} (wanted {shelf!r})")


async def fetch_all(client: httpx.AsyncClient, user_id: str, shelf: str) -> list[ShelfItem]:
    """Every book the widget can list: the newest 100.

    Used only for seeding an empty store. The widget has no pagination, so a
    shelf longer than 100 books seeds only its newest 100.
    """
    return (await fetch_shelf(client, user_id, shelf)).items


async def fetch_shelf(
    client: httpx.AsyncClient,
    user_id: str,
    shelf: str,
    etag: str | None = None,
) -> FeedResult:
    """Fetch the shelf's newest books, newest first."""
    headers = {"User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag

    try:
        response = await client.get(
            WIDGET_URL.format(user_id=user_id),
            params={
                "shelf": shelf,
                "num_books": str(WIDGET_MAX_BOOKS),
                "sort": "date_added",
                "order": "d",
                "widget_id": "1",
            },
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        raise FeedError(f"shelf request failed: {exc}") from exc

    if response.status_code == 304:
        return FeedResult(status=FeedStatus.NOT_MODIFIED, etag=etag)

    if response.status_code != 200:
        raise FeedError(f"shelf widget returned HTTP {response.status_code}")

    assert_shelf(response.text, shelf)
    return FeedResult(
        status=FeedStatus.OK,
        items=parse_items(response.text),
        etag=response.headers.get("ETag"),
    )
