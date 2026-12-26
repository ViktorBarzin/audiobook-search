"""Shelf-reader tests, against the public bookshelf widget.

Goodreads retired shelf RSS on 2026-10-28, so the shelf is read from the
widget. The wrong-shelf case is the important one: the widget answers an
unknown slug with HTTP 200 and another shelf, so without the header check a
typo would look like a page of brand-new additions to download.
"""

import html

import httpx
import pytest

from backend.goodreads.feed import FeedError, FeedStatus, fetch_all, fetch_shelf

# Mirrors the real response: HTML inside a JavaScript string, so quotes and
# slashes arrive backslash-escaped, and the book id is only in the cover link.
WIDGET_TEMPLATE = (
    "  var widget_code = '  <div class=\\\"gr_custom_container_1\\\">\\n"
    "    <h2 class=\\\"gr_custom_header_1\\\">\\n"
    "    <a style=\\\"text-decoration: none;\\\" rel=\\\"nofollow\\\" "
    "href=\\\"https://www.goodreads.com/review/list/1-reader?shelf={shelf}&amp;utm_medium=api\\\">"
    "Reader&#39;s bookshelf: {shelf}<\\/a>\\n    <\\/h2>\\n{books}  <\\/div>\\n';\n"
)

BOOK = (
    "      <div class=\\\"gr_custom_each_container_1\\\">\\n"
    "          <div class=\\\"gr_custom_book_container_1\\\">\\n"
    "            <a title=\\\"{title}\\\" rel=\\\"nofollow\\\" "
    "href=\\\"https://www.goodreads.com/review/show/9999?utm_medium=api\\\">"
    "<img alt=\\\"{title}\\\" border=\\\"0\\\" "
    "src=\\\"https://i.gr-assets.com/images/S/compressed.photo.goodreads.com/books/1390148451l/{book_id}._SY75_.jpg\\\" /><\\/a>\\n"
    "          <\\/div>\\n"
    "          <div class=\\\"gr_custom_title_1\\\">\\n"
    "            <a rel=\\\"nofollow\\\" href=\\\"https://www.goodreads.com/review/show/9999\\\">{title}<\\/a>\\n"
    "          <\\/div>\\n"
    "          <div class=\\\"gr_custom_author_1\\\">\\n"
    "            by <a rel=\\\"nofollow\\\" href=\\\"https://www.goodreads.com/author/show/1.X\\\">{author}<\\/a>\\n"
    "          <\\/div>\\n"
    "      <\\/div>\\n"
)


def build_widget(books, shelf="to-read"):
    return WIDGET_TEMPLATE.format(
        shelf=shelf,
        books="".join(
            BOOK.format(title=html.escape(b["title"]), book_id=b["book_id"], author=b["author"])
            for b in books
        ),
    )


def make_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


ONE_BOOK = [{
    "title": 'Strange Houses (Strange Houses, #1) & the "Other" One',
    "book_id": "218671839",
    "author": "Uketsu",
}]


async def test_parses_books():
    def handler(request):
        return httpx.Response(200, text=build_widget(ONE_BOOK), headers={"ETag": 'W/"abc"'})

    async with make_client(handler) as client:
        result = await fetch_shelf(client, "33074940", "to-read")

    assert result.status is FeedStatus.OK
    assert result.etag == 'W/"abc"'
    [item] = result.items
    assert item.book_id == "218671839"
    assert item.title == 'Strange Houses (Strange Houses, #1) & the "Other" One'
    assert item.author == "Uketsu"
    assert item.isbn is None


async def test_keeps_shelf_order_newest_first():
    books = [dict(ONE_BOOK[0], book_id=str(i), title=f"Book {i}") for i in (3, 2, 1)]

    def handler(request):
        return httpx.Response(200, text=build_widget(books))

    async with make_client(handler) as client:
        result = await fetch_shelf(client, "33074940", "to-read")

    assert [i.book_id for i in result.items] == ["3", "2", "1"]


async def test_not_modified_short_circuits():
    seen = {}

    def handler(request):
        seen["if_none_match"] = request.headers.get("if-none-match")
        return httpx.Response(304)

    async with make_client(handler) as client:
        result = await fetch_shelf(client, "33074940", "to-read", etag='W/"abc"')

    assert result.status is FeedStatus.NOT_MODIFIED
    assert result.items == []
    assert seen["if_none_match"] == 'W/"abc"'


async def test_wrong_shelf_is_rejected():
    """An unknown slug comes back as another shelf, which must not pass."""
    def handler(request):
        return httpx.Response(200, text=build_widget(ONE_BOOK, shelf="read"))

    async with make_client(handler) as client:
        with pytest.raises(FeedError, match="unexpected shelf"):
            await fetch_shelf(client, "33074940", "to-read")


async def test_a_page_without_a_shelf_header_is_rejected():
    def handler(request):
        return httpx.Response(200, text="<html>Sign in</html>")

    async with make_client(handler) as client:
        with pytest.raises(FeedError, match="no shelf header"):
            await fetch_shelf(client, "33074940", "to-read")


async def test_requests_newest_hundred_first():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, text=build_widget(ONE_BOOK))

    async with make_client(handler) as client:
        await fetch_shelf(client, "33074940", "to-read")

    assert "/review/custom_widget/33074940" in seen["url"]
    assert "sort=date_added" in seen["url"]
    assert "order=d" in seen["url"]
    assert "shelf=to-read" in seen["url"]
    assert "num_books=100" in seen["url"]


async def test_http_error_raises_feed_error():
    def handler(request):
        return httpx.Response(404)

    async with make_client(handler) as client:
        with pytest.raises(FeedError, match="HTTP 404"):
            await fetch_shelf(client, "33074940", "to-read")


async def test_fetch_all_returns_the_widget_books():
    books = [dict(ONE_BOOK[0], book_id=str(i)) for i in range(100)]

    def handler(request):
        return httpx.Response(200, text=build_widget(books))

    async with make_client(handler) as client:
        items = await fetch_all(client, "33074940", "to-read")

    assert len({i.book_id for i in items}) == 100


async def test_javascript_escapes_in_titles_are_undone():
    """The widget escapes ' and $ inside its JavaScript string (seen live 2026-12-26)."""
    books = [
        {"title": "Seek the Traitor\\'s Son", "book_id": "1", "author": "A"},
        {"title": "Beauty Junkies: Inside Our \\$15 Billion Obsession", "book_id": "2", "author": "B"},
    ]

    def handler(request):
        return httpx.Response(200, text=build_widget(books))

    async with make_client(handler) as client:
        result = await fetch_shelf(client, "33074940", "to-read")

    assert [i.title for i in result.items] == [
        "Seek the Traitor's Son",
        "Beauty Junkies: Inside Our $15 Billion Obsession",
    ]
