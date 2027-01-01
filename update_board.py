"""Verify and publish the official Andong market board pointer and recent price facts."""

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from price_rows import IncompleteTable, price_rows, valid_row

HOST = "adnacf.co.kr"
HOME_URL = f"https://{HOST}/web/"
BOARD_PATH = "/web/bbs/board.php"
BOARD_URL = f"https://{HOST}{BOARD_PATH}"
SEARCH_QUERY = "공판장 시세표"
SEARCH_URL = f"https://{HOST}/web/bbs/search.php?" + urlencode({
    "sfl": "wr_subject",
    "stx": SEARCH_QUERY,
})
PUBLIC_URL = "https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/board.json"
WORKER_URL = "https://andong-nh-market-sync.junhyuk7-lee.workers.dev/v1/"
DATE_INGEST_URL = WORKER_URL + "official-listings"
DATE_READ_URL = WORKER_URL + "auction-dates"
BOARD_NAME = re.compile(r"price_?[0-9]{4}")
POST_ID = re.compile(r"[1-9][0-9]{0,17}")
TOTAL = re.compile(r"Total\s+(0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)\s*건\s+([1-9][0-9]*)\s*페이지")
KOREAN_DATE = re.compile(
    r"(?<![0-9])([0-9]{4})\s*년\s*([0-9]{1,2})\s*월\s*([0-9]{1,2})"
    r"(?:\s*일|(?=\s*\(\s*[월화수목금토일]\s*\)))"
)
PRICE_COLUMNS = {"최고가", "최저가", "평균가"}
PRICE_VALUE = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
PUBLIC_RETRY_DELAYS = (0, 5, 10, 15) + (30,) * 9
VOID_TAGS = set("area base br col embed hr img input link meta param source track wbr".split())
INACTIVE_TAGS = {"noscript", "script", "style", "template"}
LOG = logging.getLogger(__name__)


class DiscoveryError(Exception):
    """An HTTP response or official page does not provide enough evidence."""


class AccessDenied(DiscoveryError):
    """Stop the run on an explicit refusal or rate limit."""


class OfficialForbidden(AccessDenied):
    """The official HTML source refused a request with HTTP 403."""


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_bytes(url, accept, max_bytes):
    request = Request(url, headers={
        "User-Agent": "AndongMarketBoardPointer/1.0",
        "Accept": accept,
        "Cache-Control": "no-cache",
    })
    try:
        with build_opener(RejectRedirects()).open(request, timeout=15) as response:
            if response.geturl() != url or response.status != 200:
                raise DiscoveryError("Unexpected HTTP response URL or status")
            payload = response.read(max_bytes + 1)
            if len(payload) > max_bytes:
                raise DiscoveryError("HTTP response exceeds size limit")
            return payload, response.headers
    except HTTPError as error:
        status = error.code
        error.close()
        if status in (401, 403, 429):
            raise AccessDenied(f"HTTP {status}") from error
        raise DiscoveryError(f"HTTP {status}") from error
    except (URLError, OSError, HTTPException) as error:
        raise DiscoveryError("HTTP request failed") from error


def fetch_html(url):
    # Keep official-site traffic serial and spaced, including discovery.
    time.sleep(1.25)
    try:
        payload, headers = fetch_bytes(url, "text/html", 8 * 1024 * 1024)
    except AccessDenied as error:
        cause = error.__cause__
        denied = OfficialForbidden if isinstance(cause, HTTPError) and cause.code == 403 else AccessDenied
        raise denied(f"Official site {urlsplit(url).path}: {error}") from error
    if headers.get_content_type() != "text/html":
        raise DiscoveryError("Official response is not HTML")
    try:
        return payload.decode(headers.get_content_charset() or "utf-8")
    except (LookupError, UnicodeError) as error:
        raise DiscoveryError("Official HTML decoding failed") from error


@dataclass
class Element:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    closed: bool = False

    def elements(self, tag=None, css_class=None):
        stack = list(reversed(self.children))
        while stack:
            item = stack.pop()
            if isinstance(item, Element) and item.tag not in INACTIVE_TAGS:
                if (tag is None or item.tag == tag) and (
                    css_class is None or css_class in item.attrs.get("class", "").split()
                ):
                    yield item
                stack.extend(reversed(item.children))

    def text(self):
        chunks = []
        stack = list(reversed(self.children))
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                chunks.append(item)
            elif item.tag not in INACTIVE_TAGS:
                if item.tag in {"br", "div", "p", "li", "section", "tr"}:
                    stack.append(" ")
                stack.extend(reversed(item.children))
        return " ".join("".join(chunks).split())


class PageParser(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = {}
        for key, value in attrs:
            # Ambiguous attributes cannot be used as publication evidence.
            attributes[key] = (value or "") if key not in attributes else ""
        element = Element(tag, attributes)
        self.stack[-1].children.append(element)
        if tag not in VOID_TAGS:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack[index].closed = True
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def board_link(href, base_url, *, detail=False):
    """Return the board and optional row ID of a permitted official link."""
    if not href or any(character.isspace() or ord(character) < 32 for character in href):
        return None
    try:
        url = urlsplit(urljoin(base_url, href))
        query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    if (
        url.scheme not in {"http", "https"}
        or url.netloc.lower() != HOST
        or url.path != BOARD_PATH
        or url.fragment
    ):
        return None
    allowed = {"bo_table", "page", "wr_id"} if detail else {"bo_table", "page"}
    if query.keys() - allowed or any(len(values) != 1 for values in query.values()):
        return None
    table = query.get("bo_table", [""])[0]
    page = query.get("page", ["1"])[0]
    post = query.get("wr_id", [""])[0]
    if not BOARD_NAME.fullmatch(table):
        return None
    if detail:
        if not POST_ID.fullmatch(post) or not POST_ID.fullmatch(page):
            return None
    elif page != "1":
        return None
    return table, post


def menu_boards(page, source):
    boards = set()
    for anchor in page.elements("a"):
        if anchor.text() != "시세동향":
            continue
        identity = board_link(anchor.attrs.get("href", ""), source)
        if identity:
            boards.add(identity[0])
    return boards


def page_title(page):
    titles = list(page.elements("title"))
    return titles[0].text().partition("|")[0].strip() if len(titles) == 1 else ""


def trade_date(title):
    dates = KOREAN_DATE.findall(title)
    if len(dates) != 1:
        return None
    try:
        return dt.date(*(int(part) for part in dates[0]))
    except ValueError:
        return None


def listing_posts(page, listing_url, table, number=1):
    contexts = list(page.elements(css_class="board-list"))
    # The title may omit the page number, but the listing stats must match exactly.
    if len(contexts) != 1 or not re.fullmatch(rf"시세동향\s+(?:{number}\s*)?페이지", page_title(page)):
        raise DiscoveryError("Expected an official listing page")
    board_fields = [
        element.attrs.get("value")
        for element in page.elements("input")
        if element.attrs.get("name") == "bo_table" and element.attrs.get("type") == "hidden"
    ]
    if board_fields != [table]:
        raise DiscoveryError("Listing board identity does not match the menu")
    context = contexts[0]
    stats = list(context.elements(css_class="board-info"))
    bodies = list(context.elements("tbody"))
    count = TOTAL.fullmatch(stats[0].text()) if len(stats) == 1 else None
    if not count or count[2] != str(number) or len(bodies) != 1:
        raise DiscoveryError("Expected a listing table and a matching page number and post count")
    body = bodies[0]
    subjects = list(body.elements("td", css_class="td-subject"))
    if count[1] == "0":
        empty_cells = [cell.text() for cell in body.elements("td")]
        if subjects or empty_cells != ["게시물이 없습니다."]:
            raise DiscoveryError("Zero posts is inconsistent with the listing table")
        return 0, []
    posts = []
    for tr in body.elements("tr"):
        subject = next(tr.elements("td", css_class="td-subject"), None)
        if subject is None:
            continue
        anchor = next(subject.elements("a"), None)
        if anchor is None:
            raise DiscoveryError("Missing listing post link")
        identity = board_link(anchor.attrs.get("href", ""), listing_url, detail=True)
        title = anchor.text()
        listed_on = trade_date(title)
        if not identity or identity[0] != table or listed_on is None:
            raise DiscoveryError(f"Invalid post identity or trade date on listing page {number}")
        posts.append((identity[1], title, listed_on))
    if not posts:
        raise DiscoveryError("A nonempty listing has no subject row")
    return int(count[1].replace(",", "")), posts


def has_priced_row(article):
    for content in article.elements(css_class="view-content"):
        for table in content.elements("table"):
            price_indexes = ()
            for row in table.elements("tr"):
                cells = [
                    cell.text().replace(" ", "")
                    for cell in row.children
                    if isinstance(cell, Element) and cell.tag in {"td", "th"}
                ]
                headings = {value: index for index, value in enumerate(cells)}
                if PRICE_COLUMNS <= headings.keys():
                    price_indexes = tuple(headings[column] for column in PRICE_COLUMNS)
                elif price_indexes and max(price_indexes) < len(cells) and all(
                    PRICE_VALUE.fullmatch(cells[index]) for index in price_indexes
                ):
                    return True
    return False


def verify_detail(page, detail_url, table, post, title, listed_on):
    identities = [
        board_link(meta.attrs.get("content", ""), detail_url, detail=True)
        for meta in page.elements("meta")
        if meta.attrs.get("property") == "og:url"
    ]
    articles = list(page.elements("article", css_class="board-view"))
    if identities != [(table, post)] or len(articles) != 1:
        raise DiscoveryError("Detail board or post ID does not match the listing row")
    article = articles[0]
    heading = next((
        element
        for headline in article.elements(css_class="headline")
        for element in headline.elements()
        if element.tag in {"h4", "h5"}
    ), None)
    heading_text = heading.text() if heading else ""
    shortened = re.fullmatch(r"(.{8,}?)(?:\.{2,}|…)", title)
    matching_title = heading_text == title or (
        shortened and heading_text.startswith(shortened[1].rstrip())
    )
    if not matching_title or trade_date(heading_text) != listed_on:
        raise DiscoveryError("Detail title or trade date does not match the listing row")
    if not has_priced_row(article):
        raise DiscoveryError("Detail view content has no numeric row under the expected price columns")


def fetch_detail(fetch, listing_url, table, row):
    post, title, listed_on = row
    url = f"{listing_url}&wr_id={post}"
    detail = PageParser(fetch(url)).root
    verify_detail(detail, url, table, post, title, listed_on)
    return next(detail.elements("article", css_class="board-view"))


def first_page(fetch, table):
    listing_url = f"{BOARD_URL}?bo_table={table}"
    listing = PageParser(fetch(listing_url)).root
    if menu_boards(listing, listing_url) - {table}:
        raise DiscoveryError("Listing navigation points to another current board")
    total, posts = listing_posts(listing, listing_url, table)
    return listing_url, table, total, posts, listing


def discover_board(fetch, *, listing_only=False, homepage_first=False):
    failures = []
    # Automated probes use the same public menu as the Worker. Search can be
    # restricted independently. Never try another source after access denial.
    sources = (("official site search", SEARCH_URL), ("official homepage", HOME_URL))
    for label, source in (reversed(sources) if homepage_first else sources):
        try:
            if source == SEARCH_URL:
                LOG.info("Querying official site search for %s", SEARCH_QUERY)
            page = PageParser(fetch(source)).root
            if source == SEARCH_URL and page_title(page) != "전체검색 결과":
                raise DiscoveryError("Expected the official site-wide search results page")
            boards = menu_boards(page, source)
            if len(boards) != 1:
                raise DiscoveryError("Expected one unambiguous official 시세동향 board link")
            table = boards.pop()
            result = first_page(fetch, table)
            if listing_only:
                return result
            listing_url, table, total, posts, _ = result
            first = fetch_detail(fetch, listing_url, table, posts[0]) if posts else None
            LOG.info("Verified %s using %s", listing_url, label)
            return listing_url, table, total, posts, first
        except AccessDenied:
            raise
        except DiscoveryError as error:
            LOG.info("%s failed: %s", label, error)
            failures.append(f"{label}: {error}")
    raise DiscoveryError("; ".join(failures))


def discover(fetch=fetch_html):
    return discover_board(fetch)[0]


def atomic_write(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary_path = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)


POST_LIMIT = 30
TRADING_DAYS = 14
MAX_ROWS = 5000
MAX_DETAIL_BYTES = 2 * 1024 * 1024
INDEX = "market-index.json"
HISTORY = "history-index.json"
CHECKS = ".github/price-checks.json"
KST = dt.timezone(dt.timedelta(hours=9))
# Official auction closure (KST), mapped to the last expected trading session.
# https://adnacf.co.kr/web/data/editor/2612/2e3049d4c84d78e49ac5ca350150df5e_1798073713_2612.png
CLOSED_SESSIONS = {dt.date(2027, 1, day): "2026-12-31" for day in (1, 2, 3)}


def timestamp(instant):
    return instant.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_detail(identity, rows):
    if not 0 < len(rows) <= MAX_ROWS:
        raise DiscoveryError("Invalid price row count")
    data = {"schemaVersion": 1, **identity, "rows": rows}
    payload = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    if len(payload) > MAX_DETAIL_BYTES:
        raise DiscoveryError("Price file exceeds client limit")
    return payload


def history_bytes(entries, generated):
    ordered = sorted(entries, key=lambda e: (e["tradeDate"], e["boTable"], int(e["wrId"])), reverse=True)
    data = {"schemaVersion": 1, "checkedAt": generated, "entries": ordered}
    return (json.dumps(data, indent=2) + "\n").encode()


def price_path(table, post):
    if not BOARD_NAME.fullmatch(table) or not POST_ID.fullmatch(post):
        raise DiscoveryError("Invalid price identity")
    return Path("prices") / table / f"{post}.json"


def previous_prices(root):
    path = root / INDEX
    if not path.exists():
        return {}
    index = json.loads(path.read_bytes())
    if index["schemaVersion"] != 1:
        raise DiscoveryError("Unknown local index version")
    result = {}
    for entry in index["entries"]:
        table, post = entry["boTable"], entry["wrId"]
        path = root / price_path(table, post)
        if not path.is_file():
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            continue
        price = json.loads(data)
        identity = {"boTable": table, "wrId": post, "tradeDate": entry["tradeDate"]}
        rows = price["rows"]
        day = dt.date.fromisoformat(entry["tradeDate"])
        if (price == {"schemaVersion": 1, **identity, "rows": rows}
                and day.isoformat() == entry["tradeDate"] and day.weekday() != 6
                and len(data) <= MAX_DETAIL_BYTES and isinstance(rows, list) and 0 < len(rows) <= MAX_ROWS
                and all(valid_row(row) for row in rows)):
            result[table, post] = (identity, data)
    return result


def trading_window(items, date_key):
    """Reserve slots for fourteen distinct dates, then take the newest other posts."""
    primary = {}
    for i, item in enumerate(items):
        primary.setdefault(date_key(item), i)
        if len(primary) == TRADING_DAYS:
            break
    chosen = set(primary.values())
    for i in range(len(items)):
        if len(chosen) == POST_LIMIT:
            break
        chosen.add(i)
    return [items[i] for i in sorted(chosen)]


def recent_prices(fetch, cached, today, listing=None):
    if listing is None:
        listing_url, table, total, posts, first = discover_board(fetch)
    else:
        listing_url, table, total, posts, _ = listing
        first = fetch_detail(fetch, listing_url, table, posts[0]) if posts else None
    page = 1
    while True:
        if len({post for post, _, _ in posts}) != len(posts) or len(posts) > total:
            raise DiscoveryError("Inconsistent post count or repeated post in listing")
        eligible = [row for row in posts if row[2].weekday() != 6]
        if len(posts) == total or (len(eligible) >= POST_LIMIT
                                   and len({row[2] for row in eligible}) >= TRADING_DAYS):
            break
        page += 1
        if page > 10:
            raise DiscoveryError("Insufficient trading dates within ten listing pages")
        url = f"{listing_url}&page={page}"
        count, more = listing_posts(PageParser(fetch(url)).root, url, table, page)
        if count != total:
            raise DiscoveryError("Listing changed during refresh")
        posts.extend(more)
    eligible.sort(key=lambda row: (row[2], int(row[0])), reverse=True)
    if not eligible and any(board == table for board, _ in cached):
        raise DiscoveryError("An active board unexpectedly has no trading dates")
    # A new board can start empty. Keep verified days from its predecessor.
    prices = [pair for (board, _), pair in cached.items() if board != table]
    window = trading_window(eligible, lambda item: item[2])
    older = [row for row in window if row[2] != window[0][2] and (table, row[0]) in cached]
    rotation = older[-today.toordinal() % len(older)] if older else None
    refreshed = set()
    for row in window:
        post, _, day = row
        identity = {"boTable": table, "wrId": post, "tradeDate": day.isoformat()}
        old = cached.get((table, post))
        if day != eligible[0][2] and row != rotation and old and old[0] == identity:
            prices.append(old)
            continue
        LOG.info("Checking %s/%s (%s)", table, post, day)
        article = first if row == posts[0] else fetch_detail(fetch, listing_url, table, row)
        try:
            rows = price_rows(article, replacing=old is not None)
        except IncompleteTable as error:
            raise DiscoveryError(f"Incomplete sheet {table}/{post}: {error}") from error
        prices.append((identity, encode_detail(identity, rows)))
        refreshed.add((table, post))
    prices.sort(key=lambda pair: (pair[0]["tradeDate"], pair[0]["boTable"] == table,
                                  int(pair[0]["wrId"])), reverse=True)
    return listing_url, trading_window(prices, lambda pair: pair[0]["tradeDate"]), refreshed


def rollover(root, entries, checked_at, cached, refreshed):
    """Move verified expired entries into history without rereading archived sheets."""
    current = {(e["boTable"], e["wrId"]) for e in entries}
    history = {}
    if (root / HISTORY).exists():
        archive = json.loads((root / HISTORY).read_bytes())
        if archive["schemaVersion"] != 1:
            raise DiscoveryError("Unknown history index version")
        for entry in archive["entries"]:
            key = entry["boTable"], entry["wrId"]
            if key not in current:
                history[key] = entry
    # A checkout made before per-file tracking can use its previous publication time.
    previous = json.loads((root / INDEX).read_bytes())["checkedAt"] if cached else checked_at
    checks = json.loads((root / CHECKS).read_bytes()) if (root / CHECKS).exists() else {}
    for key, (identity, data) in cached.items():
        if key not in current and identity["tradeDate"] >= "2025-01-01":
            digest = hashlib.sha256(data).hexdigest()
            history[key] = {**identity, "sha256": digest, "verifiedAt": checks.get(digest, previous)}
    retained = {}
    for entry in entries:
        digest = entry["sha256"]
        key = entry["boTable"], entry["wrId"]
        retained[digest] = checked_at if key in refreshed else checks.get(digest, previous)
    return history_bytes(history.values(), checked_at), (json.dumps(retained, indent=2) + "\n").encode()


@dataclass(frozen=True)
class ProbeSnapshot:
    payload: bytes
    table: str
    complete: bool
    refresh_due: bool = False


def probe_snapshot(root, cached, instant, *, refused_refresh=False):
    """Check the complete v1 checkout before skipping any official requests."""
    pointer = root / "board.json"
    if not (cached and pointer.is_file() and (root / HISTORY).is_file()):
        return None
    payload = pointer.read_bytes()
    board = json.loads(payload)
    index = json.loads((root / INDEX).read_bytes())
    checked = dt.datetime.strptime(index["checkedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    if checked > instant:
        raise DiscoveryError("Future verification timestamp in checkout")
    url = board.get("listingUrl", "")
    link = board_link(url, HOME_URL)
    if (not link or url != f"{BOARD_URL}?bo_table={link[0]}"
            or board != {"schemaVersion": 1, "listingUrl": url, "checkedAt": index["checkedAt"]}
            or len(cached) != len(index["entries"])):
        return None
    latest = index["entries"][0]
    verified = dt.datetime.strptime(latest["verifiedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    local = instant.astimezone(KST)
    today = local.date()
    if (verified > checked or latest["tradeDate"] > today.isoformat()
            or latest["tradeDate"] < max(identity["tradeDate"] for identity, _ in cached.values())):
        raise DiscoveryError("Invalid latest verification in checkout")
    # Keep the 18:30 and 20:30 freshness checks, even during long closures.
    if ((refused_refresh or local.time() < dt.time(18, 30))
            and latest["tradeDate"] == CLOSED_SESSIONS.get(today)
            and verified.astimezone(KST).date().isoformat() >= latest["tradeDate"]):
        LOG.info("Auction closed on %s KST. Keeping verified %s prices and timestamps.",
                 today, latest["tradeDate"])
        return ProbeSnapshot(payload, link[0], True)
    if refused_refresh:
        return None
    if instant - checked >= dt.timedelta(hours=24):
        # The pointer still identifies a validated URL, but old prices must be rechecked.
        return ProbeSnapshot(payload, link[0], False, refresh_due=True)
    done = (latest["boTable"] == link[0] and verified.astimezone(KST).date() == today
            and latest["tradeDate"] == today.isoformat())
    if done:
        LOG.info("Already verified prices for %s KST. No source requests.", today)
    return ProbeSnapshot(payload, link[0], done)


def official_entries(fetch, listing, today):
    url, table, total, posts, _ = listing
    if len(posts) > total or len({row[0] for row in posts}) != len(posts):
        raise DiscoveryError("Inconsistent official listing post count")
    entries = []
    for post, title, day in posts:
        # The original 321 headline says Thursday's date with Friday's weekday.
        # Match the audited correction only with evidence from the sheet itself.
        if (table, post, day) == ("price2025", "321", dt.date(2025, 12, 25)):
            article = fetch_detail(fetch, url, table, (post, title, day))
            if not (re.search(r"\(\s*금\s*\)", title) and any(
                    re.search(r"2025년\s*12월\s*26(?![0-9])", cell.text())
                    for content in article.elements(css_class="view-content")
                    for cell in content.elements("td"))):
                raise DiscoveryError("Unconfirmed date for price2025/321")
            day = dt.date(2025, 12, 26)
        if day > today:
            raise DiscoveryError("Future trading date in listing")
        if day.year >= 2025 and day.weekday() != 6:
            entries.append({"boTable": table, "wrId": post, "tradeDate": day.isoformat(), "title": title})
    return entries


def update_board(path=None, *, fetch=fetch_html, now=lambda: dt.datetime.now(dt.timezone.utc),
                 preview_root=None, probe=False, on_listing=None):
    root = path.parent if path else preview_root
    # Retain the lightweight pointer-only preview for callers that supply no directory.
    instant = now()
    today = instant.astimezone(KST).date()
    if root is None:
        listing_url, prices = discover(fetch), []
    else:
        cached = previous_prices(root)
        snapshot = probe_snapshot(root, cached, instant) if probe else None
        listing = None
        if snapshot:
            table = snapshot.table
            if snapshot.complete:
                return snapshot.payload
            try:
                LOG.info("Checking official board %s directly", table)
                listing = first_page(fetch, table)
                if (snapshot.refresh_due and today not in CLOSED_SESSIONS
                        and not menu_boards(listing[4], listing[0])
                        and not any(day == today for _, _, day in listing[3])):
                    LOG.info("No current board confirmation. Rechecking official menu.")
                    listing = None
            except AccessDenied:
                raise
            except DiscoveryError as error:
                LOG.info("Re-discovering current board: %s", error)
        if probe or on_listing:
            listing = listing or discover_board(fetch, listing_only=True, homepage_first=probe)
            rows = official_entries(fetch, listing, today)
            active = [item for (board, _), (item, _) in cached.items() if board == listing[1]]
            newest = lambda item: (item["tradeDate"], int(item["wrId"]))
            if active and (not rows or max(map(newest, rows)) < max(map(newest, active))):
                raise DiscoveryError("Latest official listing regressed")
            if on_listing and rows:
                on_listing(rows)
            if snapshot and not snapshot.refresh_due and listing[1] == table and all(
                    (table, row["wrId"]) in cached and
                    cached[table, row["wrId"]][0]["tradeDate"] == row["tradeDate"] for row in rows):
                LOG.info("No new trading date. Keeping current public bytes.")
                return snapshot.payload
        listing_url, prices, refreshed = recent_prices(fetch, cached, today, listing)
        if cached and (not prices or prices[0][0]["tradeDate"] < max(
                identity["tradeDate"] for identity, _ in cached.values())):
            raise DiscoveryError("Latest trading date regressed")
    if prices and prices[0][0]["tradeDate"] > today.isoformat():
        raise DiscoveryError("Future trading date in source")
    checked_at = timestamp(now())
    payload = (json.dumps({
        "schemaVersion": 1,
        "listingUrl": listing_url,
        "checkedAt": checked_at,
    }, indent=2) + "\n").encode("utf-8")
    if root is None:
        return payload
    entries = [{**identity, "sha256": hashlib.sha256(data).hexdigest()} for identity, data in prices]
    history, checks = rollover(root, entries, checked_at, cached, refreshed)
    verified = json.loads(checks)
    for entry in entries:
        entry["verifiedAt"] = verified[entry["sha256"]]
    index = {"schemaVersion": 1, "checkedAt": checked_at, "entries": entries}
    index_data = (json.dumps(index, indent=2) + "\n").encode()
    LOG.info("Verified %d price sheets over %d trading days. Index SHA-256 %s", len(entries),
             len({entry["tradeDate"] for entry in entries}), hashlib.sha256(index_data).hexdigest())
    if path is not None:
        # All downloads, parsing and validation must complete before any file is replaced.
        for identity, data in prices:
            target = root / price_path(identity["boTable"], identity["wrId"])
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_bytes() != data:
                atomic_write(target, data)
        (root / CHECKS).parent.mkdir(parents=True, exist_ok=True)
        atomic_write(root / CHECKS, checks)
        atomic_write(root / HISTORY, history)
        atomic_write(root / INDEX, index_data)
        atomic_write(path, payload)
    return payload


def fetch_public(url):
    payload, _ = fetch_bytes(url, "*/*", MAX_DETAIL_BYTES)
    return payload


def verify_published(expected, *, fetch=fetch_public, pause=time.sleep):
    market = None
    if isinstance(expected, Path):
        root = expected.parent
        index = (root / INDEX).read_bytes()
        pending = {PUBLIC_URL: expected.read_bytes(), urljoin(PUBLIC_URL, INDEX): index,
                   urljoin(PUBLIC_URL, HISTORY): (root / HISTORY).read_bytes()}
        entries = json.loads(index)["entries"]
        if entries:
            latest = entries[0]
            path = price_path(latest["boTable"], latest["wrId"])
            data = (root / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != latest["sha256"]:
                raise DiscoveryError("Latest local price file disagrees with the index")
            pending[urljoin(PUBLIC_URL, path.as_posix())] = data
            market = (index, data)
    else:
        pending = {PUBLIC_URL: expected}

    for attempt, delay in enumerate(PUBLIC_RETRY_DELAYS, start=1):
        if delay:
            pause(delay)
        for url, payload in list(pending.items()):
            try:
                if fetch(url) == payload:
                    LOG.info("Anonymous public file matches: %s", url)
                    del pending[url]
                else:
                    LOG.info("Attempt %d returned stale bytes: %s", attempt, url)
            except AccessDenied:
                raise
            except DiscoveryError as error:
                LOG.info("Attempt %d failed for %s: %s", attempt, url, error)
        if not pending:
            return market
    raise DiscoveryError("Anonymous public file did not match: " + ", ".join(pending))


def archive_dates(fetch, today):
    """Read official current and historical listing pages, never GitHub dates."""
    current = discover_board(fetch, listing_only=True)
    current_url, active, _, _, page = current
    boards = [active]
    for anchor in page.elements("a"):
        years = re.fullmatch(r"(\d{4})(?:\s*[~～-]\s*(\d{4}))?", anchor.text())
        link = board_link(anchor.attrs.get("href", ""), current_url)
        if years and int(years[2] or years[1]) >= 2025 and link and link[0] not in boards:
            boards.append(link[0])
    entries = []
    for table in boards:
        url = f"{BOARD_URL}?bo_table={table}"
        if table == active:
            _, _, total, posts, _ = current
        else:
            total, posts = listing_posts(PageParser(fetch(url)).root, url, table)
        number = 1
        while len(posts) < total:
            number += 1
            if number > 100:
                raise DiscoveryError("Official archive exceeds 100 pages per board")
            next_url = f"{url}&page={number}"
            count, more = listing_posts(PageParser(fetch(next_url)).root, next_url, table, number)
            if count != total:
                raise DiscoveryError("Official archive changed while reading")
            posts.extend(more)
        entries.extend(official_entries(fetch, (url, table, total, posts, None), today))
    if not entries:
        raise DiscoveryError("Official archive contained no trading dates")
    return entries


class WorkerPending(DiscoveryError):
    """Cloudflare cannot yet confirm the published GitHub bytes."""


def _worker_post(url, data, label):
    token = os.environ.get("ANDONG_DATE_INGEST_TOKEN")
    if not token:
        raise DiscoveryError("Missing calendar ingest credential")
    request = Request(url, data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                      headers={"User-Agent": "AndongMarketBoardPointer/1.0",
                               "Content-Type": "application/json", "Accept": "application/json"})
    request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with build_opener(RejectRedirects()).open(request, timeout=20) as response:
            if response.status != 200 or response.geturl() != url:
                raise DiscoveryError(f"Unexpected {label} response")
            return json.loads(response.read(1024))
    except HTTPError as error:
        error.close()
        # During a Worker rollout one edge can still have the previous routes.
        deploying = error.code == 404 and url == WORKER_URL + "sync-market"
        kind = WorkerPending if deploying or error.code in (409, 503) else DiscoveryError
        raise kind(f"{label} failed HTTP {error.code}") from error
    except (OSError, HTTPException, ValueError) as error:
        raise DiscoveryError(f"{label} failed") from error


def verify_worker_market(index, price, *, get=fetch_public, pause=time.sleep):
    """Compare against the exact anonymously verified GitHub bytes, including whitespace."""
    latest = json.loads(index)["entries"][0]
    expected = {key: latest[key] for key in ("tradeDate", "boTable", "wrId", "sha256")}
    expected["indexSha256"] = hashlib.sha256(index).hexdigest()
    price_url = WORKER_URL + "latest-price.json?sha256=" + expected["sha256"]

    def matches():
        try:
            return get(WORKER_URL + INDEX) == index and get(price_url) == price
        except AccessDenied:
            raise
        except DiscoveryError:
            return False

    if matches():
        return
    accepted = False
    for delay in (0, 3, 8):
        if delay:
            pause(delay)
        if not accepted:
            try:
                ack = _worker_post(WORKER_URL + "sync-market", expected, "Market sync")
                if ack != {"ok": True}:
                    raise DiscoveryError("Worker did not acknowledge market sync")
                accepted = True
            except WorkerPending as error:
                LOG.info("%s", error)
        if matches():
            return
    raise DiscoveryError("Public Worker market files did not match verified GitHub bytes")


def send_dates(entries, *, now=lambda: dt.datetime.now(dt.timezone.utc)):
    checked_at = timestamp(now())
    for start in range(0, len(entries), 100):
        batch = entries[start:start + 100]
        data = {"schemaVersion": 1, "checkedAt": checked_at, "entries": batch}
        ack = _worker_post(DATE_INGEST_URL, data, f"Calendar delivery batch {start // 100 + 1}")
        if ack != {"ok": True, "accepted": len(batch)}:
            raise DiscoveryError("Calendar did not acknowledge all dates")
    LOG.info("Calendar accepted %d official listing entries", len(entries))


def try_send_dates(entries):
    # Never withhold the GitHub price publication on a calendar outage.
    # The public verification step independently checks and repairs a missed date.
    try:
        send_dates(entries)
    except DiscoveryError as error:
        LOG.warning("Calendar delivery pending: %s", error)


def verify_calendar(expected, *, fetch=fetch_html, get=fetch_public, send=send_dates, today=None):
    """Confirm the latest date or full bootstrap. Repair using fresh site data only."""
    def key(row):
        return row["boTable"], row["wrId"], row["tradeDate"]

    def confirmed():
        try:
            data = json.loads(get(f"{DATE_READ_URL}?verify={time.time_ns()}"))
        except AccessDenied:
            raise
        except DiscoveryError:
            return False  # The calendar returns 503 before its first import.
        actual = {key(row): row["title"] for row in data["entries"]}
        return data["schemaVersion"] == 1 and all(
            key(row) in actual and ("title" not in row or actual[key(row)] == row["title"])
            for row in expected)

    if not expected or confirmed():
        return
    if len(expected) == 1 and "title" not in expected[0]:
        table = expected[0]["boTable"]
        if not BOARD_NAME.fullmatch(table):
            raise DiscoveryError("Invalid official board")
        entries = official_entries(fetch, first_page(fetch, table), today or dt.datetime.now(KST).date())
        if key(expected[0]) in {key(row) for row in entries}:
            send(entries)
            if confirmed():
                return
    raise DiscoveryError("Public calendar is missing verified trading dates")


def discover_for_cli(path, *, probe, on_listing, fetch=fetch_html,
                     now=lambda: dt.datetime.now(dt.timezone.utc)):
    instant = now()
    try:
        return update_board(path, preview_root=Path.cwd(), probe=probe, on_listing=on_listing,
                            fetch=fetch, now=now)
    except OfficialForbidden:
        # A holiday keepalive is optional only for a complete, verified last session.
        # Never advance checkedAt/verifiedAt or manufacture a holiday trading date.
        local = instant.astimezone(KST)
        if (not probe or path is None or local.date() not in CLOSED_SESSIONS
                or local.time() < dt.time(18, 30)):
            raise
        cached = previous_prices(path.parent)
        saved = probe_snapshot(path.parent, cached, instant, refused_refresh=True)
        if not saved:
            raise
        LOG.warning("::warning::Official site HTTP 403 during auction closure. "
                    "Evening refresh deferred. Keeping %s prices with original timestamps.",
                    CLOSED_SESSIONS[local.date()])
        return saved.payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    discovery = commands.add_parser("discover", help="Verify the board and recent prices, then print the pointer")
    discovery.add_argument("--write", type=Path, help="Write this pointer and the feed in its parent directory")
    discovery.add_argument("--probe", action="store_true", help="Avoid rewriting a verified unchanged feed")
    discovery.add_argument("--sync-dates", action="store_true", help="Also send live listing dates to the Worker")
    commands.add_parser("dates-only", help="Bootstrap the calendar directly from all 2025+ listing pages")
    verification = commands.add_parser("verify", help="Compare the local feed against public raw GitHub")
    verification.add_argument("--file", type=Path, required=True)
    verification.add_argument("--check-dates", action="store_true", help="Confirm and repair latest calendar date")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.command == "discover":
            sys.stdout.buffer.write(discover_for_cli(
                args.write, probe=args.probe, on_listing=try_send_dates if args.sync_dates else None))
        elif args.command == "dates-only":
            entries = archive_dates(fetch_html, dt.datetime.now(KST).date())
            send_dates(entries)
            verify_calendar(entries)
            LOG.info("Public calendar verified for %d official dates", len(entries))
        else:
            market = verify_published(args.file)
            if args.check_dates and market:
                verify_calendar(json.loads(market[0])["entries"][:1])
                LOG.info("Calendar verification complete")
                verify_worker_market(*market)
                LOG.info("Worker market index and latest price match verified GitHub bytes")
    except (DiscoveryError, OSError, ValueError, KeyError, TypeError) as error:
        LOG.error("Market board update failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
