import asyncio
import hashlib
import logging
import re
import httpx
from bs4 import BeautifulSoup

from backend.goodreads.isbn import to_isbn13
from backend.goodreads.matcher import Candidate
from backend.goodreads.sources import SourceUnavailable, rows_to_candidates
from backend.models import AudiobookResult, AudiobookDetail

logger = logging.getLogger(__name__)

# libgen.li is the one mirror that still answers. Measured from the cluster on
# 2026-12-26: libgen.vg, .is, .rs, .st, .la, .gl and .bz time out or refuse,
# and library.lol shows a court-order seizure notice.
LIBGEN_MIRROR = "https://libgen.li"

# A dropped connection to a healthy libgen is common enough to matter: measured
# ~12% of searches on 2026-08-16 while libgen.li itself answered in under 3s.
# Without a retry that blip returned zero results and read, from the outside,
# exactly like an IP block.
SEARCH_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = 2.0


class LibGenScraper:
    """Library Genesis ebook search. Direct search without JS challenges."""

    TIMEOUT = 15.0
    # libgen.li searches mostly answer in under a second, but one took 39 s on
    # 2026-12-26 and others timed out at 40-60 s.
    SEARCH_TIMEOUT = 45.0
    USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

    def __init__(self):
        self.client = httpx.AsyncClient(
            timeout=self.TIMEOUT,
            headers={"User-Agent": self.USER_AGENT},
            follow_redirects=True,
        )

    async def close(self):
        await self.client.aclose()

    async def reachable(self) -> bool:
        """Does libgen answer at all? For deciding whether paid work can help."""
        try:
            r = await self.client.get(LIBGEN_MIRROR, timeout=self.SEARCH_TIMEOUT)
        except httpx.HTTPError:
            return False
        return r.status_code < 500

    # ------------------------------------------------------------------ #
    # Direct download (ads.php -> get.php)                                #
    # ------------------------------------------------------------------ #
    # libgen.li serves the file free, but only via a two-step flow — the
    # ads.php landing page carries a single-use keyed get.php link that must be
    # fetched with ads.php as the Referer. A plain GET of ads.php yields HTML.

    GET_LINK_RE = re.compile(r'href=["\'](get\.php\?[^"\']*key=[^"\']+)["\']', re.I)
    FILENAME_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.I)

    @staticmethod
    def _extract_get_link(html: str) -> str | None:
        """Pull the keyed `get.php?md5=..&key=..` link out of an ads.php page."""
        m = LibGenScraper.GET_LINK_RE.search(html or "")
        return m.group(1) if m else None

    @staticmethod
    def _filename_from_disposition(header: str | None) -> str | None:
        """Read the filename out of a Content-Disposition header.

        libgen.li emits a leading space inside the quotes, so strip aggressively.
        """
        if not header:
            return None
        m = LibGenScraper.FILENAME_RE.search(header)
        if not m:
            return None
        return m.group(1).strip().strip('"').strip() or None

    @staticmethod
    def _looks_like_ebook(data: bytes | None) -> bool:
        """Reject challenge/error pages served with a 200.

        Magic-byte matching is not enough: a MOBI begins with the PalmDB name
        field (arbitrary text), so only the negative check is reliable.
        """
        if not data or len(data) < 1024:
            return False
        head = data[:64].lstrip().lower()
        return not (head.startswith(b"<!doctype") or head.startswith(b"<html"))

    MD5_RE = re.compile(r"^[a-f0-9]{32}$", re.I)

    @staticmethod
    def _hash_matches(data: bytes, md5: str) -> bool:
        """Confirm the bytes are the file we asked for.

        libgen serves a truncated transfer with a 200 and no error: on
        2026-09-04 cdn3.booksdl.lc returned exactly 1,048,576 bytes of a ~2 MB
        epub, then 121,017 bytes on the next attempt. A prefix still begins
        "PK\\x03\\x04", so _looks_like_ebook passes it and Calibre would take a
        corrupt book. The md5 is what we asked for, so it verifies the answer
        for free.

        Some callers hold a libgen id rather than a hash; there is nothing to
        compare those against, so they skip the check.
        """
        if not LibGenScraper.MD5_RE.match(md5 or ""):
            return True
        return hashlib.md5(data).hexdigest() == md5.lower()

    DOWNLOAD_ATTEMPTS = 3

    async def download_file(self, md5: str) -> tuple[bytes | None, str | None]:
        """Fetch an ebook by md5 from libgen. Returns (bytes, filename).

        Retries a dropped transfer: libgen has closed the connection partway
        through a file (788,696 of 1,176,897 bytes on 2026-08-16), and one blip
        should not fail an ingest. The keyed get.php link is single-use, so each
        attempt starts again from ads.php.
        """
        for attempt in range(1, self.DOWNLOAD_ATTEMPTS + 1):
            data, filename = await self._download_once(md5)
            if data:
                return data, filename
            if attempt < self.DOWNLOAD_ATTEMPTS:
                logger.info(
                    "Retrying libgen download for %s (attempt %d/%d)",
                    md5, attempt + 1, self.DOWNLOAD_ATTEMPTS,
                )
                await asyncio.sleep(2 * attempt)
        return None, None

    async def _download_once(self, md5: str) -> tuple[bytes | None, str | None]:
        mirror = LIBGEN_MIRROR
        ads_url = f"{mirror}/ads.php?md5={md5}"
        try:
            r = await self.client.get(ads_url, timeout=30)
            r.raise_for_status()
        except Exception as e:
            logger.warning(f"LibGen ads page failed for {md5}: {e}")
            return None, None

        link = self._extract_get_link(r.text)
        if not link:
            logger.warning(f"LibGen: no keyed download link on ads page for {md5}")
            return None, None

        dl_url = f"{mirror}/{link.lstrip('/')}"
        try:
            # Referer is load-bearing — libgen.li rejects the keyed URL without it.
            resp = await self.client.get(dl_url, headers={"Referer": ads_url}, timeout=120)
            resp.raise_for_status()
        except Exception as e:
            logger.warning(f"LibGen download failed for {md5}: {e}")
            return None, None

        data = resp.content
        if not self._looks_like_ebook(data):
            logger.warning(
                f"LibGen returned {len(data)} bytes of non-ebook content for {md5}"
            )
            return None, None

        if not self._hash_matches(data, md5):
            logger.warning(
                "LibGen served a truncated or wrong file for %s: %d bytes hash "
                "to %s. Discarding.",
                md5, len(data), hashlib.md5(data).hexdigest(),
            )
            return None, None

        filename = self._filename_from_disposition(
            resp.headers.get("content-disposition")
        ) or f"{md5}.epub"
        logger.info(f"LibGen direct download OK: {filename} ({len(data)} bytes)")
        return data, filename

    async def search(self, query: str) -> list[AudiobookResult]:
        """Search libgen for ebooks, for the web page.

        An empty result table is an answer ("no such book") and returns []; an
        unreachable libgen raises SourceUnavailable after the retries.
        """
        html = await self._get_with_retry(
            {
                "req": query,
                "columns[]": ["t", "a"],
                "objects[]": "f",
                # Fiction too, as in search_candidates: l alone hid novels.
                "topics[]": ["l", "f"],
                "res": "25",
            },
            what=repr(query),
        )
        return self._parse_results(html)

    async def search_by_isbn(self, isbn: str | None) -> list[Candidate]:
        """Look a book up by identifier, returning downloadable files.

        libgen indexes ISBN-13 only: querying the ISBN-10 that Goodreads supplies
        returns an empty result set rather than an error, so the conversion is
        required for this path to find anything.
        """
        isbn13 = to_isbn13(isbn)
        if not isbn13:
            return []

        html = await self._get_with_retry(
            {"req": isbn13, "objects[]": "f", "res": "25"},
            what=f"ISBN {isbn13}",
        )
        return rows_to_candidates(html)

    async def search_candidates(self, query: str) -> list[Candidate]:
        """Search by free text, returning Candidates rather than UI results.

        Kept separate from search() so the interactive UI's result shape stays
        untouched while the pipeline gets the language and byte-size fields it
        needs to judge a match.
        """
        html = await self._get_with_retry(
            {
                "req": query,
                "columns[]": ["t", "a"],
                "objects[]": "f",
                # l = the main (mostly non-fiction) collection, f = fiction.
                # Asking for l alone hid every novel on Anca's shelf: six books
                # between 2026-09-08 and 2026-09-27 missed while libgen had them.
                "topics[]": ["l", "f"],
                "res": "25",
            },
            what=repr(query),
        )
        return rows_to_candidates(html)

    # Every search goes through here. The pipeline attempts each book exactly
    # once, so "" and "not found" must not look alike: an unreachable libgen
    # raises SourceUnavailable instead of returning empty, letting the poller
    # defer the book rather than spend its single attempt.
    async def _get_with_retry(self, params: dict, what: str) -> str:
        last_error: Exception | None = None
        for attempt in range(1, SEARCH_ATTEMPTS + 1):
            try:
                r = await self.client.get(
                    f"{LIBGEN_MIRROR}/index.php", params=params,
                    timeout=self.SEARCH_TIMEOUT,
                )
                r.raise_for_status()
                return r.text
            except httpx.HTTPError as e:
                last_error = e
                # str(e) is empty for the httpx connection errors this
                # actually hits, so the TYPE is the only usable detail.
                logger.warning(
                    "LibGen search for %s failed (attempt %d/%d): %s: %s",
                    what, attempt, SEARCH_ATTEMPTS, type(e).__name__, e,
                )
                if attempt < SEARCH_ATTEMPTS:
                    await asyncio.sleep(RETRY_BACKOFF_SECONDS)

        raise SourceUnavailable(
            f"libgen unreachable for {what}: {type(last_error).__name__}: {last_error}"
        )

    def _parse_results(self, html: str) -> list[AudiobookResult]:
        """Read libgen.li's result table into rows for the web page."""
        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table", class_="table-striped")
        if not table:
            return []

        results = []
        rows = table.find_all("tr")[1:]  # Skip header

        for row in rows[:25]:
            try:
                cols = row.find_all("td")
                if len(cols) < 9:
                    continue

                title = cols[0].get_text(strip=True)
                author = cols[1].get_text(strip=True) or None
                year = cols[3].get_text(strip=True)
                size = cols[6].get_text(strip=True)
                ext = cols[7].get_text(strip=True).upper()

                # Extract MD5 from links in last column
                md5 = None
                for link in cols[8].find_all("a", href=True):
                    md5_match = re.search(r"md5=([a-fA-F0-9]{32})", link.get("href", ""), re.IGNORECASE)
                    if md5_match:
                        md5 = md5_match.group(1).lower()
                        break

                if not md5 or not title:
                    continue

                format_str = f"{ext} ({year})" if year else ext

                results.append(AudiobookResult(
                    id=f"libgen:{md5}",
                    title=title,
                    author=author,
                    format=format_str,
                    size=size,
                    url=f"{LIBGEN_MIRROR}/ads.php?md5={md5}",
                    cover_url=None,
                    source="libgen",
                    content_type="ebook",
                ))
            except Exception as e:
                logger.warning(f"Failed to parse LibGen result: {e}")
                continue

        return results

    async def get_detail(self, md5: str) -> AudiobookDetail:
        """The download link for a libgen book, for the web page's download step.

        libgen.li has no metadata API, so the title and author come from the
        search row the page already shows.
        """
        ads_url = f"{LIBGEN_MIRROR}/ads.php?md5={md5}"
        return AudiobookDetail(
            id=f"libgen:{md5}",
            title="Unknown",
            url=ads_url,
            # What the web page posts back to /download, which reads the md5 off it.
            magnet_url=ads_url,
            source="libgen",
            content_type="ebook",
        )
