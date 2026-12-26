"""OceanofPDF, the second ebook source after libgen.

oceanofpdf.com sits behind a Cloudflare JS challenge, so its pages are fetched
through FlareSolverr. The cookies of each solved page, the Cloudflare clearance
among them, go along with the next request, so the challenge is not solved
afresh for every page. (A FlareSolverr session would do the same, but each one
holds a browser open until destroyed, and a pod that restarts mid-session would
leak it.) A book comes in three steps:

1. A search page lists books as links to
   /authors/<author>/pdf-epub-<title>-download[-<digits>]/, with the title, the
   author, sometimes the language, and the formats ("[PDF] [EPUB]").
2. The book page carries one form per format, posting `id` and `filename` to
   Fetching_Resource.php. Its answer is an ad page whose script holds the real
   file URL on an fsN.oceanofpdf.com host.
3. That file host answers 403 to httpx even with FlareSolverr's clearance
   cookie, because Cloudflare checks the TLS fingerprint. curl_cffi
   impersonating Chrome gets the file.

The pipeline's model is md5-centric: a Candidate's md5 identifies it in the
seen-store and in dedupe. A book here has no hash before download, so its id is
the md5 of its page URL, which is stable across searches.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import zipfile
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from backend.goodreads.matcher import Candidate
from backend.goodreads.sources import SourceUnavailable
from backend.models import AudiobookDetail, AudiobookResult

logger = logging.getLogger(__name__)

FLARESOLVERR_URL = os.getenv(
    "FLARESOLVERR_URL", "http://flaresolverr.servarr.svc.cluster.local"
).rstrip("/")

SITE = "https://oceanofpdf.com"
BOOK_PATH_RE = re.compile(r"^/authors/[a-z0-9-]+/[a-z0-9-]+/?$")
FETCH_ACTION = f"{SITE}/Fetching_Resource.php"
# The file URL sits JSON-escaped in the ad page's script: "\u0026" for "&".
FILE_URL_RE = re.compile(r"https://fs\d+\.oceanofpdf\.com/[^\"'\s<>]+")
FORMATS_RE = re.compile(r"\[(PDF|EPUB)\]", re.IGNORECASE)
LANGUAGE_RE = re.compile(r"Language:\s*\"?([A-Za-z][A-Za-z ,]*[A-Za-z])")
# Filenames and titles carry the site's name: "OceanofPDF.com_Piranesi.epub",
# "/OceanofPDF.com/Piranesi.epub", "Piranesi - OceanofPDF.com".
BRANDING_RE = re.compile(r"[\s_\-|]*(?:www\.)?OceanofPDF(?:\.com)?[\s_\-|]*", re.IGNORECASE)

# Below this a "book" is an error page or a stub.
MIN_FILE_BYTES = 10_000


@dataclass(frozen=True)
class Book:
    """One book a search page lists."""

    url: str
    title: str
    author: str | None
    language: str | None
    formats: tuple[str, ...]
    cover_url: str | None = None

    @property
    def id(self) -> str:
        return book_id(self.url)

    @property
    def best_format(self) -> str:
        return "epub" if "epub" in self.formats else "pdf"


@dataclass(frozen=True)
class FileForm:
    """One of a book page's download forms."""

    server: str
    filename: str

    @property
    def ext(self) -> str:
        return self.filename.rsplit(".", 1)[-1].lower() if "." in self.filename else ""


def book_id(url: str) -> str:
    """The stable 32-hex id the pipeline stores in place of a file md5."""
    return hashlib.md5(canonical_url(url).encode()).hexdigest()


def canonical_url(url: str) -> str:
    """A book page URL without its fragment or query, ending in a slash."""
    parts = urlsplit(url)
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    return f"{SITE}{path}"


def is_book_url(url: str) -> bool:
    parts = urlsplit(url or "")
    return parts.scheme == "https" and parts.netloc == "oceanofpdf.com" and bool(
        BOOK_PATH_RE.match(parts.path)
    )


def strip_branding(text: str) -> str:
    return BRANDING_RE.sub(" ", text or "").strip(" _-|")


def _field(meta: Tag, label: str) -> str | None:
    """The text after "<strong>Label: </strong>" in a result's metadata box."""
    for strong in meta.find_all("strong"):
        if strong.get_text(strip=True).rstrip(":").lower() != label.lower():
            continue
        value = strong.next_sibling
        text = value.strip() if isinstance(value, str) else ""
        return text or None
    return None


def parse_search(html: str) -> list[Book]:
    """The books a search page lists, each once."""
    soup = BeautifulSoup(html or "", "html.parser")
    books: dict[str, Book] = {}
    for article in soup.find_all("article"):
        link = article.select_one("a.entry-title-link") or article.find("a", href=True)
        if not link or not is_book_url(link.get("href", "")):
            continue
        url = canonical_url(link["href"])
        if url in books:
            continue
        meta = article.find(class_="postmetainfo")
        label = article.get("aria-label") or ""
        formats = tuple(sorted({f.lower() for f in FORMATS_RE.findall(label)})) or ("pdf",)
        image = article.select_one("img.entry-image")
        books[url] = Book(
            url=url,
            title=strip_branding(link.get_text(" ", strip=True)),
            author=_field(meta, "Author") if meta else None,
            language=_field(meta, "Language") if meta else None,
            formats=formats,
            cover_url=(image.get("data-src") or image.get("src")) if image else None,
        )
    return list(books.values())


def parse_book_page(html: str) -> tuple[list[FileForm], str | None]:
    """A book page's download forms, EPUB first, and the language it states."""
    soup = BeautifulSoup(html or "", "html.parser")
    forms: list[FileForm] = []
    for form in soup.find_all("form"):
        if (form.get("action") or "").rstrip("/") != FETCH_ACTION:
            continue
        server = form.find("input", attrs={"name": "id"})
        filename = form.find("input", attrs={"name": "filename"})
        if not server or not filename or not server.get("value") or not filename.get("value"):
            continue
        forms.append(FileForm(server=server["value"], filename=filename["value"]))
    forms.sort(key=lambda f: 0 if f.ext == "epub" else 1)
    match = LANGUAGE_RE.search(soup.get_text(" "))
    return forms, (match.group(1).strip() if match else None)


def file_url_from(html: str) -> str | None:
    """The real file URL from Fetching_Resource.php's answer."""
    text = (html or "").replace("\\u0026", "&").replace("&amp;", "&").replace("\\/", "/")
    match = FILE_URL_RE.search(text)
    return match.group(0) if match else None


def looks_like(data: bytes, ext: str) -> bool:
    """An EPUB is a zip and a PDF starts %PDF; anything small is a stub."""
    if not data or len(data) <= MIN_FILE_BYTES:
        return False
    if ext == "epub":
        return data[:4] == b"PK\x03\x04"
    if ext == "pdf":
        return data[:1024].lstrip().startswith(b"%PDF")
    return False


def clean_filename(name: str) -> str:
    stem, dot, ext = os.path.basename(name or "").rpartition(".")
    stem = strip_branding(stem.replace("_", " ")) if dot else ""
    return f"{' '.join(stem.split()) or 'book'}.{ext.lower()}" if dot else "book.epub"


def unbrand_epub(data: bytes) -> bytes:
    """Drop the site's name from an EPUB's title, which is what Calibre files it under.

    Returns the input unchanged when there is nothing to strip or the archive
    cannot be read.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as src:
            container = src.read("META-INF/container.xml").decode("utf-8", "replace")
            match = re.search(r'full-path="([^"]+)"', container)
            if not match:
                return data
            opf_name = match.group(1)
            opf = src.read(opf_name).decode("utf-8")

            def fix(m: re.Match[str]) -> str:
                return f"{m.group(1)}{strip_branding(m.group(2))}{m.group(3)}"

            fixed = re.sub(r"(<dc:title[^>]*>)(.*?)(</dc:title>)", fix, opf, flags=re.S)
            if fixed == opf:
                return data
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as dst:
                for info in src.infolist():
                    body = fixed.encode("utf-8") if info.filename == opf_name else src.read(info)
                    # mimetype must stay first and stored, which infolist order keeps.
                    dst.writestr(info, body)
            return out.getvalue()
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as e:
        logger.info("Left an OceanofPDF EPUB's metadata alone: %s", e)
        return data


class OceanOfPDF:
    """Search and download from oceanofpdf.com through FlareSolverr."""

    # A challenge took 14 s to solve on 2026-12-26; FlareSolverr gives up at this.
    SOLVE_TIMEOUT_MS = 90_000
    FILE_TIMEOUT = 120.0

    def __init__(self, flaresolverr_url: str = FLARESOLVERR_URL):
        self.flaresolverr_url = flaresolverr_url
        self.client = httpx.AsyncClient(timeout=self.SOLVE_TIMEOUT_MS / 1000 + 30)
        self._cookies: list[dict[str, str]] = []

    async def close(self) -> None:
        await self.client.aclose()

    async def _command(self, payload: dict) -> dict:
        try:
            r = await self.client.post(f"{self.flaresolverr_url}/v1", json=payload)
        except httpx.HTTPError as e:
            raise SourceUnavailable(f"FlareSolverr unreachable: {type(e).__name__}: {e}") from e
        try:
            data = r.json()
        except ValueError as e:
            raise SourceUnavailable(f"FlareSolverr answered {r.status_code} with no JSON") from e
        if not isinstance(data, dict) or data.get("status") != "ok":
            message = data.get("message") if isinstance(data, dict) else None
            raise SourceUnavailable(f"FlareSolverr could not fetch the page: {message or r.status_code}")
        return data

    async def _fetch(self, url: str, post_data: str | None = None) -> str:
        """A page's HTML, past the challenge. Raises SourceUnavailable."""
        payload: dict = {
            "cmd": "request.post" if post_data is not None else "request.get",
            "url": url,
            "maxTimeout": self.SOLVE_TIMEOUT_MS,
        }
        if post_data is not None:
            payload["postData"] = post_data
        if self._cookies:
            payload["cookies"] = self._cookies
        data = await self._command(payload)
        solution = data.get("solution") or {}
        cookies = [{"name": str(c["name"]), "value": str(c["value"])}
                   for c in solution.get("cookies") or []
                   if isinstance(c, dict) and c.get("name") and "value" in c]
        if cookies:
            self._cookies = cookies
        status = solution.get("status")
        if status != 200:
            raise SourceUnavailable(f"oceanofpdf.com answered {status} for {url}")
        return str(solution.get("response") or "")

    async def find(self, query: str) -> list[Book]:
        return parse_search(await self._fetch(f"{SITE}/?s={quote_plus(query)}"))

    # --- the web page --------------------------------------------------------

    async def search(self, query: str) -> list[AudiobookResult]:
        return [
            AudiobookResult(
                id=f"oceanofpdf:{urlsplit(b.url).path.strip('/')}",
                title=b.title,
                author=b.author,
                format=" ".join(f.upper() for f in b.formats),
                url=b.url,
                cover_url=b.cover_url,
                source="oceanofpdf",
                content_type="ebook",
            )
            for b in await self.find(query)
        ]

    def get_detail(self, path: str) -> AudiobookDetail | None:
        url = canonical_url(f"{SITE}/{path.strip('/')}")
        if not is_book_url(url):
            return None
        return AudiobookDetail(
            id=f"oceanofpdf:{path.strip('/')}", title="Unknown", url=url,
            magnet_url=url, source="oceanofpdf", content_type="ebook",
        )

    # --- the Goodreads pipeline ---------------------------------------------

    async def search_by_isbn(self, isbn: str | None) -> list[Candidate]:
        """OceanofPDF has no ISBN search; the text search does the work."""
        return []

    async def search_candidates(self, query: str) -> list[Candidate]:
        return [
            Candidate(
                md5=b.id, title=b.title, author=b.author, ext=b.best_format,
                language=b.language, size_bytes=None, source="oceanofpdf", url=b.url,
            )
            for b in await self.find(query)
        ]

    # --- download -----------------------------------------------------------

    async def download(self, url: str) -> tuple[bytes | None, str | None]:
        """Fetch a book's file from its page URL: (bytes, filename), EPUB first.

        Returns (None, None) when the page offers no usable file, and raises
        SourceUnavailable when the site or FlareSolverr cannot be got past.
        """
        if not is_book_url(url):
            raise ValueError(f"not an OceanofPDF book page: {url!r}")
        forms, language = parse_book_page(await self._fetch(canonical_url(url)))
        if not forms:
            logger.warning("No download form on the OceanofPDF page %s", url)
            return None, None
        for form in forms:
            answer = await self._fetch(
                FETCH_ACTION, post_data=f"id={quote_plus(form.server)}&filename={quote_plus(form.filename)}",
            )
            file_url = file_url_from(answer)
            if not file_url:
                logger.warning("No file link in OceanofPDF's answer for %s", form.filename)
                continue
            data = await self._get_file(file_url)
            if not looks_like(data, form.ext):
                logger.warning("OceanofPDF served %d bytes that are not a %s for %s",
                               len(data), form.ext, form.filename)
                continue
            if form.ext == "epub":
                data = unbrand_epub(data)
            logger.info("OceanofPDF download OK: %s (%d bytes, language %s)",
                        form.filename, len(data), language or "not stated")
            return data, clean_filename(form.filename)
        return None, None

    async def _get_file(self, file_url: str) -> bytes:
        try:
            async with AsyncSession(impersonate="chrome", timeout=self.FILE_TIMEOUT) as s:
                r = await s.get(file_url)
        except RequestException as e:
            raise SourceUnavailable(f"OceanofPDF file host unreachable: {type(e).__name__}: {e}") from e
        if r.status_code >= 500 or r.status_code in (403, 429):
            raise SourceUnavailable(f"OceanofPDF file host answered {r.status_code}")
        if r.status_code != 200:
            return b""
        return r.content
