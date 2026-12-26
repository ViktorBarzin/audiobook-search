# Goodreads → Calibre auto-ingest for Anca

**Status:** built and live · **Date:** 2026-08-16, revised 2026-09-27 and 2026-12-26 · **Owner:** Viktor
**Repo:** `book-search` · **Namespace:** `ebooks`

> [!NOTE]
> **Sources since 2026-12-26.** Anna's Archive shut down for good on 2026-12-16, and a
> copycat domain sells fake memberships, so every AA path is removed, along with Stacks
> (which only pulled from AA) and MyAnonamouse. LibGen (libgen.li, the one mirror that still
> answers) is the primary source. OceanofPDF is the fallback, asked only when LibGen has no
> confident match; its pages come through FlareSolverr and its files through curl_cffi. The
> sections below that describe Anna's Archive record the state of 2026-08 to 2026-12.

## What this delivers

When Anca adds a book to her Goodreads `to-read` shelf, it is found, checked by Claude,
downloaded, imported into Calibre, placed on a shelf owned by her calibre-web account and
sent to her Kindle, with nobody in the loop. She does nothing differently; she keeps using
Goodreads exactly as she does today.

Scope boundaries: there is no human review or approval step (since 2026-09-27 a Claude
check confirms each pick instead), and the existing interactive book-search UI behaves exactly as
it does today. Kindle sending started manual and became automatic on 2026-08-21; see
[Kindle forwarding](#kindle-forwarding) and the [2026-09-27 review](#review-2026-09-27).

## Starting state (verified live, 2026-08-15/16)

Each figure below was checked live during this session; a few earlier notes had gone out of date.

```stats
576 | books on her to-read shelf
3.2 | additions per week (2026)
77% | of recent adds carry an ISBN
76% | findable on LibGen today
```

**Goodreads side — nothing built yet.** `grep -ri goodreads ~/code` returns zero hits; today's
flow is a chat recipe, not code. The public RSS endpoint
`review/list_rss/33074940?shelf=to-read&per_page=100&sort=date_added&order=d` returns items
carrying title, author, ISBN, `book_id`, `user_date_added` and `user_shelves`.

| Measurement | Value | How it was obtained |
|---|---|---|
| Books on her `to-read` shelf | 576 | RSS pagination; her profile reports 591 |
| Additions during 2026 | 104 → ~3.2/week | grouped by `user_date_added` |
| Additions in August 2026 | 17 | same |
| ISBN present in last 100 adds | 77% | `isbn` field on the 100 newest items |
| Findable on LibGen today | 76% | matcher replay over her 25 newest adds |

**Feed mechanics.** The feed advertises no WebSub hub, so no true push subscription exists.
It does return a weak `ETag` and answers `If-None-Match` with `304 Not Modified`, which makes
frequent polling inexpensive — a quiet check costs a few hundred bytes instead of ~380 KB.

**Download side.** `book-search` (FastAPI, ns `ebooks`) already provides `/search`, `/download`,
`/api/download-url`, `/api/download-status`, `/api/send-to-kindle`, a `_cwa_login()` session
helper, `dedupe.py` (checks the Calibre library and ingest dir), and `_notify_slack()`.
Download job state is in-memory and does not survive a pod restart.

> [!WARNING]
> **LibGen is currently the only working source.** Anna's Archive, MyAnonamouse and the Stacks
> fast-download path all return nothing today, so the pipeline's delivered value rests on
> LibGen alone until one of them is restored.

**Source availability differs from what the code currently targets:**

- **Anna's Archive is unreachable from our egress.** Every AA search URL redirects to
  `&check=1`, DDoS-Guard's verification step, which returns `403` from both the cluster pod
  and the devvm on IP `176.12.22.76`. FlareSolverr solves Cloudflare, not DDoS-Guard, and
  reports "Error solving the challenge" for `.gd`, `.gl` and `.pk`. The shared headful Chrome
  (`homelab browser`, real Chrome + stealth.js) also lands on "Sorry, we could not verify your
  browser automatically". One `.org` fetch through FlareSolverr did succeed earlier in the
  session (249 KB, "Challenge not detected!"), so the path appears intermittent rather than
  uniformly closed.
- **MyAnonamouse session is expired** — `/mam-status` reports
  `{"authenticated": false, "msg": "Invalid session - Other"}`.
- **Stacks** is running but reports `fast_download: unavailable`; its last queue entry
  (2026-08-02) ended in a mirror failure.
- **LibGen works** and is currently the only live source. Its result rows mix mangled titles
  such as `Strange Houses9780063433168; 006343...` with records for unrelated books.
- **LibGen ISBN lookup works but isn't wired in yet.** `index.php?req=<isbn>` returns the correct
  edition record, but `_search_li()` pins `columns[]=["t","a"]`, so title/author is the only
  key in play today. ISBN results are *edition* rows; the file rows hang off `edition.php?id=`,
  which needs a second hop.

**Calibre side.** One shared library on NFS (410 books, `/calibre-library`). CWA users:
`admin` (Viktor), `anca` (kindle `ancaelena98_4RMJsy@kindle.com`), `mghe`, `Guest`. Existing
shelves include "Anca's Good read list (goodreads…)" (4 books) and "Anca" (3), both owned by
admin. `POST /shelf/add/<shelf_id>/<book_id>` requires `check_shelf_edit_permissions`, which a
public shelf grants to any account holding the edit-shelves role — so the admin session
book-search already uses can write to a public shelf owned by her user.

> [!IMPORTANT]
> **Why match strictness is the central concern.** A deliberately simple title+author matcher
> run over her 25 newest adds paired *"Untitled (A Court of Thorns and Roses, #6)"* with
> **The Journal of Roman Studies**, and *"Malachite"* with **Analytica Chimica Acta**; two
> further "hits" were raw HTML fragments. With no review step, the matching rules are the only
> thing standing between her shelf and a wrong book.

## Decisions

| Decision | Choice |
|---|---|
| Trigger shelf | `to-read` |
| Existing 576 books | Seeded as already-seen; no downloads. Backfill stays available as an explicit command |
| Destination | Calibre library + a shelf owned by her CWA user, then her Kindle (automatic since 2026-08-21; skips books already in Calibre, pdf-only books and files over 14 MB) |
| Not-confident match | Skip. No human review queue; since 2026-09-27 a Claude check confirms each confident match, up to three candidates per book |
| Retry policy | One attempt per book; outages, and since 2026-09-27 empty libgen answers, are retried on later cycles, up to three rounds |
| Placement | New module in `book-search`, run as a small always-on poller |
| Watch cadence | 2-minute loop using conditional GET |
| State store | Shared Postgres (`pg-cluster`, ns `dbaas`) |
| Formats | epub preferred → azw3/mobi/fb2 → pdf last |
| Languages | English only |
| Second source | OceanofPDF, asked only when LibGen has no confident match (since 2026-12-26; Anna's Archive before, now closed) |
| Blocked by IP | Retry through NordVPN egress; one hardcoded instance until nordvpn-as-a-service lands |
| Reporting | `#alerts` only, and only when something happens |
| Go-live gate | Replay the matcher over ~50 of her books and hand-check before downloads are enabled |
| Shelf | id 6, "Goodreads wishlist", public, owned by calibre-web user `anca` |

## Architecture

```mermaid
flowchart TD
    GR["Goodreads RSS<br/>to-read, newest first"]
    P["goodreads-sync poller<br/>2-min loop, If-None-Match"]
    DB[("Postgres goodreads_seen<br/>ns dbaas")]
    M["Matcher<br/>ISBN → title+author"]
    LG["LibGen<br/>fiction + non-fiction search, ads.php→get.php"]
    CL["Claude check<br/>claude-agent-service<br/>record, then file"]
    KI["Anca's Kindle<br/>via mail relay"]
    OP["OceanofPDF<br/>via FlareSolverr, fallback only"]
    VPN["NordVPN egress<br/>gluetun UK, HTTP proxy"]
    BS["book-search /download<br/>dedupe → ingest dir"]
    CWA["Calibre-Web-Automated<br/>HTTP upload → library"]
    SH["Shelf owned by user anca"]
    SL["#alerts"]

    GR -->|"304: sleep"| P
    P -->|"200: new items"| DB
    DB -->|"unseen only"| M
    M --> LG
    M -.->|"no confident LibGen match"| OP
    LG -.->|"blocked by IP"| VPN
    VPN -.-> LG
    M -->|"confident match, up to 3"| BS
    M -->|"no match / refused"| DB
    BS <-->|"yes / no"| CL
    BS --> CWA
    CWA -->|"book_id"| SH
    SH --> KI
    BS --> SL
    SH --> SL
```

## Poller

A small deployment in `ebooks` running the same image under a different command, separate from
the web pod so a stuck poll cannot affect the interactive UI.

```
loop:
  GET feed with If-None-Match
  304 → sleep 120s
  200 → assert channel <title> == "Anca E.'s bookshelf: to-read"
        diff item book_ids against goodreads_seen
        process unseen items, newest first, rate-limited
        store new ETag
```

The title assertion guards a known Goodreads behaviour: an invalid shelf slug does not error,
it silently serves the `read` shelf (526 books) with a trailing space in the channel title.
Without the assertion, one bad slug would look like 526 new additions. On mismatch the poller
posts once to `#alerts` and stops processing rather than acting on the wrong shelf.

## Matching rules

Applied per item; anything not clearing the bar is recorded and skipped.

1. **Placeholder guard.** Titles matching `^Untitled \(` are Goodreads placeholders for
   unannounced books and are skipped permanently.
2. **Already-owned guard.** The existing `dedupe.py` check runs first against the Calibre
   library and the ingest directory.
3. **ISBN key** (available for ~77% of items): `index.php?req=<isbn>` → edition record →
   `edition.php?id=` → file rows.
4. **Title + author key** for the rest: compare on normalized forms — Unicode-folded,
   lowercased, series suffix `(...)` and subtitle after `:` stripped, punctuation removed.
   The author surname must match, and the normalized title must match in full rather than by
   prefix or substring.
5. **Sanity filters.** Reject rows whose parsed cells contain HTML fragments, rows below the
   existing 5 KB floor, and any row whose language is not English. A blank language counts as
   unknown rather than foreign (since 2026-09-27): such a row is accepted only on a full title
   and author match, never on an ISBN hit alone.
6. **File choice** among surviving candidates: named English before unknown language, then
   epub → azw3/mobi/fb2 → pdf, then the largest plausible file.
7. **Claude check** (since 2026-09-27). The top three confident candidates go, in order, to
   the ingest endpoint, which asks Claude whether the libgen record is the book she shelved,
   downloads it, then asks again with the file's own metadata and opening text (epub, fb2 and
   pdf; mobi and azw3 rely on the record check). Only a clear "yes" imports the book. See
   [the 2026-09-27 review](#review-2026-09-27).

The title search covers both of libgen's collections, `topics[]=l` (main) and `f` (fiction).
Until 2026-09-27 it asked for `l` alone, which left most novels out of the results.

Everything downstream of the match reuses existing code: `/download` with `source=libgen`,
`_publish_ingest_file()`, the CWA HTTP upload, `_wait_for_calibre()` for the `book_id`, then
`POST /shelf/add/<shelf_id>/<book_id>` with the `_cwa_login()` session.

## Data model

```sql
CREATE TABLE goodreads_seen (
  book_id     TEXT PRIMARY KEY,        -- Goodreads book_id
  title       TEXT NOT NULL,
  author      TEXT,
  isbn        TEXT,
  added_at    TIMESTAMPTZ,             -- user_date_added from the feed
  outcome     TEXT NOT NULL,           -- seeded|downloaded|no_match|not_found|rejected|owned|error
  reason      TEXT,                    -- why, for the non-download outcomes
  md5         TEXT,
  calibre_id  INTEGER,
  processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

The first run writes all 576 current items as `seeded`. Because outcomes are recorded rather
than inferred, a later backfill or a targeted re-run can select exactly the rows worth
retrying without redesigning anything.

## Anna's Archive and VPN egress

This section records the plan of 2026-08-16. The Wikipedia domain discovery it describes
was built and removed again on 2026-12-26, when Anna's Archive had closed and a copycat
domain had been planted in that article.

AA contributes nothing today, so the pipeline is designed to deliver its full value without
it. Two pieces of work make it opportunistic rather than hardcoded:

- **Dynamic domains.** Fetch AA's live domains from the Wikipedia article using a
  Wikimedia-compliant User-Agent (a generic browser UA gets `403` from datacenter IPs; a
  descriptive one returns `200`). The article currently lists `.gd`, `.gl` and `.pk`. Probe
  the candidates, cache the working one, and skip AA cleanly when none respond. This also
  replaces the hardcoded `.gl` constant in `annas.py`, which no longer resolves to a
  reachable endpoint.
- **Egress fallback.** A request that returns a block signature (403 plus a DDoS-Guard or
  Cloudflare interstitial) is retried through a NordVPN HTTP proxy. Implementation is one
  hardcoded gluetun instance with `SERVER_COUNTRIES="United Kingdom"` and `HTTPPROXY=on`,
  reachable at a single `VPN_PROXY_URL` env var so that repointing at the planned
  nordvpn-as-a-service is a one-line change. The NordLynx key comes from the same
  `api.nordvpn.com/v1/users/services/credentials` call the `proxy` stack already uses.

The same fallback covers LibGen if it is ever blocked, which is the more consequential case
since LibGen currently carries the whole pipeline.

## Reporting

Every book she adds produces exactly one line in `#alerts`, and nothing is said on quiet
cycles. Silence for a book that was handled reads as though nothing happened, so every
outcome speaks:

| Outcome | Message |
|---|---|
| Downloaded | `📖 Title — Author → Anca's shelf + Kindle (epub, matched by isbn)`, plus a note when the Kindle send was skipped or failed |
| Already held | `📚 Title — Author: already in Calibre, nothing to fetch` |
| Not found | `🔎 Title — Author` + a libgen.li search link + the ISBN |
| Refused by the Claude check | `🔎 Title — Author` + "Claude refused all N candidates (last: reason)" + the same link |
| Given up after retries | `⚠️ Title — Author` + the same search link |

The failure messages carry a ready-made libgen.li search (title and author surname)
because that is what happens next: Viktor opens the link in a browser, finds the book by
hand, and shares its page back (see below). Repeated errors — a source down, the feed
unreachable — are posted once and suppressed until the condition changes, so a broken
dependency cannot produce a message every two minutes.

Since 2026-11-10 that latch is kept in Postgres (`goodreads_alert`, one row per kind:
`feed` or `poller`), not in the poller's memory. A feed failure posts once and stays quiet
until a feed read succeeds, even across pod restarts and even if the error text changes in
between; every cycle still logs it. The in-memory version re-posted the same HTTP 404 14
times between 2026-10-27 and 2026-11-10, once per restart and once after each one-off
connection error.

## Adding a book by hand

When the pipeline cannot find something, the manual route needs no file transfer from the
phone. Sharing the book's link is enough:

```
POST https://book-search.viktorbarzin.me/api/download-url
Header: X-Api-Key: <book_search_api_key>
Body:   {"url": "<a libgen link, an old Anna's Archive /md5/ link, or the bare md5>"}
→ {"job_id": "..."}   poll /api/download-status/<job_id> until "done"
```

The server takes the md5 out of whatever was shared and fetches the file from libgen by
hash — which serves files libgen's own search does not index, so this works for books the
pipeline itself could not find. Measured: accepted in 8s, in Calibre 23s later. Repeated
shares of the same book collapse onto one job.

Three things had to be fixed for this to work in 2026-08, all of them consequences of
leaning on Anna's Archive, which did not answer us: the job used to give up when it could not read
AA's detail page (the md5 alone is enough), Stacks was asked before libgen and accepts a
book it can never deliver, and the endpoint blocked for over a minute waiting out an AA
metadata lookup that cannot succeed. Books arriving this way land in the shared library
rather than on her shelf, since a shared link says nothing about who it is for.

If the file is already on the phone, the alternative is the calibre-web upload page at
`calibre.viktorbarzin.me`.

## What shipped

All four rollout steps are done.

1. **VPN egress** — measured separately and reverted; AA remains unreachable (see above).
2. **Matcher + gate** — 163 tests; replayed twice over 50 real shelf items, every pick
   checked by hand, two faults found and fixed.
3. **Database and shelf** — `goodreads_sync` on the shared cluster; shelf 6 owned by her
   calibre-web user. The first run seeded exactly **576** items and downloaded nothing.
4. **Downloads enabled** — live since 2026-08-16. The full path was also exercised by
   hand end to end: *Strange Houses* → LibGen → Calibre book 497 → her shelf.

Where it lives: `backend/goodreads/` in the book-search repo (`feed`, `matcher`, `sources`,
`store`, `sync`, `runner`, `replay`, `aa_domains`), deployed as the `goodreads-sync`
Deployment in the `ebooks` namespace.

Re-running the gate at any time:

```sh
python3 -m backend.goodreads.replay --limit 50
# with the Claude check and in-memory downloads (run in the book-search pod):
python3 -m backend.goodreads.replay --limit 50 --verify --json
```

## What we learned building it

**Anna's Archive stays out of reach, and the VPN route does not help.** A separate
measurement through the new UK NordVPN egress compared blocked endpoints directly:
`annas-archive.gl` went 403 → 403, libgen error → error, Google Books 429 → 429.
NordVPN exits sit in hosting ASNs that anti-bot vendors score more harshly than a
residential address, so a datacentre exit does not beat a challenge the home IP
already fails. The egress service itself works; this consumer gains nothing from it.
The pipeline therefore runs on LibGen alone, as designed.

**The intermittent `.org` success has an explanation.** LibGen searches were dropping
roughly one connection in eight while the site was healthy, and a dropped connection
returned zero results — which reads exactly like being blocked. Both paths now retry.

**The go-live replay earned its place.** Over 50 real shelf items it produced 21
correct picks and no wrong ones, but only after two faults it exposed were fixed:

- The matcher treated *volume* markers as edition noise, so *In Search of Lost Time*
  matched "Volume 5: The Captive" — the right work, the wrong book. Volume and book
  numbers are now significant, which also stops a partial omnibus standing in for
  *1Q84* #1–3.
- A libgen timeout was indistinguishable from "this book does not exist", which under
  one-attempt-per-book meant a transient blip lost a book permanently. Source outages
  are now told apart from genuine absence and deferred to the next cycle.

**Two integration details only the live run could reveal.** `POST /shelf/add` answers
**204**, not 200, so the first version would have reported every successful shelving as
a failure. And a large import can still be in flight when the OPDS id poll gives up
after ~60s: a 24 MB epub imported correctly as book 497 but returned id `-1`, which
would have left it in the shared library and off her shelf. The id is now also read
from the Calibre database, which knows it as soon as the import commits.

**The end-to-end test found three more faults the unit tests could not.** Simulating a
fresh addition (by clearing a book's row so the poller treats it as new) exercised the
deployed path for real, and it was worth doing:

- **The wrong book reached her shelf.** *Neuromancer* downloaded and imported correctly
  as book 498, but the step that works out *which* book just arrived does a fuzzy search
  whose fallback is a single word. It searched "Gibson", matched a CISSP study guide
  co-authored by a different Gibson, and shelved that instead. The library is now asked
  directly, matching title **and** author; if it cannot say confidently which book
  arrived, nothing is shelved and the pipeline says so.
- **An interrupted download wrote a book off permanently.** LibGen closed the connection
  partway through a file (788,696 of 1,176,897 bytes) and the book was recorded as a
  terminal error — the same mistake as treating a timeout as absence. Downloads now retry
  (restarting from the landing page, since the link it hands out is single-use), and
  infrastructure failures defer the book to a later cycle, bounded at three rounds so a
  genuinely broken file stops being requested.
- **The poller was not being deployed.** The deploy step only rolled `book-search`, so the
  poller — same image, its own deployment — would have kept running whatever code it
  started with. It now rolls both.

**A book landed in Calibre twice, and the cause was ours.** The first reading of it
blamed Calibre-Web's ingest-processor for re-adding the file after its epub-fixer rewrote
it. The logs say otherwise: three requests to the ingest endpoint arrived from three
different poller pods, two of which downloaded and uploaded the same book. A book was
only recorded once its download and import had finished — a couple of minutes, given the
id lookup — so a restarted or freshly deployed poller saw no record and started again.
Books are now claimed before any work begins; an abandoned claim frees itself after
fifteen minutes, and a validation run returns its claim immediately.

Worth remembering as a method point: the first explanation fitted the evidence to hand
(CWA does rewrite the file, and does log the duplicate) and was still wrong. Counting the
requests settled it.

**Deferred work needed a way to resume.** Books are only re-examined on a cycle that
returns 200, and an unchanged shelf answers 304 indefinitely — so a book left pending by
an interrupted download, or claimed by a poller that died, was never reconsidered until
she next added something. The shelf is now fetched unconditionally every fifteen minutes.
Verified live: a row stranded `in_flight` by a killed poller resumed on its own and was
recorded `owned` once the duplicate check recognised the book had already arrived.

**Anna's Archive can be searched, but not unattended — so it is out of the automatic
path.** It refuses every client we can send at it: `httpx` directly, `httpx` replaying a
human-solved session's own cookies with a matching Chrome user-agent, FlareSolverr, the UK
VPN exit, and Playwright-driven Chrome — all 403, all from the same home address that
works fine in a person's browser. The check is on how the connection is made, not who
makes it. Only the shared headful Chrome gets through, and only after a human passes its
hCaptcha there; that session then lapses after about twenty minutes, for an
already-open tab and a fresh one alike.

The coverage it would add is real — *The Tokyo Zodiac Murders* is absent from libgen's own
search, is found this way, and its md5 downloads from libgen's `get.php` (2,103,638
bytes), which serves files libgen does not index. But a source that is available only in
the minutes after someone solves a captcha would be unavailable on nearly every cycle, so
the pipeline ran on libgen alone (Viktor's call, 2026-08-16). Since 2026-12-26 the
`fallback_source` slot holds OceanofPDF instead.

**Measured latency**, from a clean single-poller run (Middlemarch, 768 KB epub): claimed
at 3s, in Calibre at 40s, on her shelf at 43s. The stages are feed fetch 0.8s, ISBN
lookup 0.8s, title search 1.7s, download ~20s, upload and import ~17s, id resolution and
shelving ~4s. Detection adds 0–120s depending on where in the poll cycle she adds the
book, so **the wishlist-to-shelf time is typically one to two minutes**, and longer for
large files.

**Measured hit rate is 42%, not the 76% the naive matcher suggested.** That first
number counted matches a strict matcher correctly refuses. Of 50 recent shelf items:
21 download, 20 are absent from LibGen, 8 have no confident match, 1 is an unpublished
placeholder.

## Kindle forwarding

Shipped off on 2026-08-16 and switched on 2026-08-21: every book the pipeline fetches is
emailed from Calibre to Anca's Kindle address through the mail relay (Brevo). Three kinds of
book are deliberately not sent, and each is named in its `#alerts` line: a book that was
already in Calibre before she shelved it (it may already be on her device), a pdf-only book
(it does not reflow on a 6-inch screen), and a file over 14 MB (Brevo refuses messages over
20 MB once the attachment is encoded). Viktor reconfirmed this scope on 2026-09-27; other
routes into Calibre (phone shares, direct uploads) keep their own choice of recipient.

## Review, 2026-09-27

Viktor asked for a check that the pipeline still delivers to her Kindle.

**What was working.** The poller, the feed check, Calibre import, shelving and the Kindle
send. Brevo's event log shows *Believe Me* delivered to her Kindle address at 03:23 BST on
2026-08-27, twelve seconds after it reached Calibre.

**What was not.** Every book she added from 2026-09-08 to 2026-09-27 (eight in a row)
missed, and none reached Calibre by hand afterwards. Six of the seven English ones were on
LibGen with a matching English epub. The title search asked for `topics[]=l`, LibGen's main
collection, which leaves out its fiction collection, and her shelf is mostly novels. This had
been the case since launch; *The Tokyo Zodiac Murders*, which needed fetching by hash in
August, is found by the title search now. Two smaller faults showed up alongside it: LibGen
sometimes answers an ISBN lookup with an empty page that looks exactly like a real absence
(the same lookup returned six files seconds later), and two matcher rules refused correct
rows (an ISBN-10 ending in X inside a title, and a blank language field read as foreign).

**What changed.**

| Change | Why |
|---|---|
| Search both collections, `l` and `f` | Her novels live in `f` |
| Empty answers retried on later cycles, up to three rounds | An empty page is not proof of absence |
| ISBN-10 check letter treated as bookkeeping; blank language treated as unknown | Both refused correct books |
| Claude check before and after download, up to three candidates | Viktor asked for a second opinion on each pick |

The Claude check runs in the ingest endpoint, through claude-agent-service's chat endpoint
with the token book-search already holds for its rescue agent. It asks about the LibGen
record first, so a refused file is never downloaded, and then about the downloaded file's
own metadata and opening text. Only a clear "yes" imports the book. If Claude cannot be
reached, the book waits for a later cycle rather than going through unchecked.

**Go-live replay.** The gate ran over the 50 newest shelf items with the new code, with
downloads held in memory only, and every pick was checked by hand:

```stats
28 | picks accepted, all correct
1 | wrong pick caught by Claude
2 | picks held up by LibGen download errors
67% | of English books now arrive (42% on the August sample)
```

The caught pick was *Medea*: the matcher accepted "Medea: SparkNotes Literature Guide"
(the title matches once the subtitle is dropped, and the author cell names Euripides), and
Claude refused it as a study guide. The two download errors were LibGen's mirror closing
connections and answering 503; Claude had already said yes to both records, and live they
are retried on a later cycle. Of the 19 skipped items, 5 are Romanian titles, 8 are not on
LibGen, and 6 are omnibus editions or much-translated classics the strict title rule
declines, as it did before.

**Live retry.** The eight English misses were set back to pending and the deployed poller
took them through the whole path. Every delivery below is confirmed by Brevo's event log:

| Book | Outcome |
|---|---|
| *My Dark Desire* | Calibre 519, her shelf, delivered to her Kindle |
| *The Sword of Kaigen* | Calibre 520, delivered |
| *The Viceroys* | Calibre 521, delivered |
| *The Midnight Train* | Calibre 522, delivered |
| *Romanov* | Calibre 523, delivered on the second cycle, after LibGen's mirror answered 503 on the first |
| *Release Me* | Calibre 524, delivered after a hand repair of the fault described below |
| *Epilogue of Kings* | Correct miss: not on LibGen |
| *May We Feed the King* | Correct miss after three empty rounds |

Two further faults surfaced during the retry and were fixed the same day:

- **A broken download deferred the whole book.** LibGen's mirror cut *Release Me*'s file off
  at 2 of 2.8 MB on every attempt and answered 503 for *Romanov*'s, while other copies were
  on offer. A failed download now moves on to the next confident candidate, and the book waits
  only when no file arrived.
- **A slow shelf step skipped the Kindle send.** Calibre-Web took over 30 s to answer while it
  processed *Release Me*; the timeout escaped after the import, the endpoint answered 500, and
  the book was never sent. A retry would then have recorded it as already held and never sent
  it either. A shelf failure is now reported like any other shelf error and the Kindle step
  still runs. *Release Me* itself was shelved and sent by hand once.

A deploy restarts both pods, and a book in flight at that moment loses one of its three
attempts to the dropped connection. Two books did during
this rollout, and their counters were set back by hand.

## Known limitations

These follow from decisions above and are recorded so they are not surprises later.

- **New releases are usually missed.** Books published within the last few months are often
  absent from LibGen; one attempt per book means a title that appears later is not picked up.
  *May We Feed the King*, which she shelved on 9 August, remains an example: it was still
  absent from LibGen after three rounds on 2026-09-27.
- **Romanian and French titles are skipped** under the English-only rule; two of her last 25
  additions fall into this group.
- **A pdf-only book is delivered as a pdf** to Calibre and her shelf, and is not sent to her
  Kindle, where it would read poorly.
- **A scanned pdf, a mobi or an azw3 gets the record check only**, since the Claude check has
  no text to read in them.
- **The library is shared**, so her wishlist books appear in the same 410-book library you
  use. The shelf distinguishes them; the library does not.
