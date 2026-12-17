"""Discover and publish the official Andong market-price board pointer."""

import argparse
import datetime as dt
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
BOARD_NAME = re.compile(r"price_?[0-9]{4}")
POST_ID = re.compile(r"[1-9][0-9]*")
TOTAL = re.compile(r"Total\s+(0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)\s*건\s+1\s*페이지")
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
        raise DiscoveryError(f"HTTP {status}") from error
    except (URLError, OSError, HTTPException) as error:
        raise DiscoveryError("HTTP request failed") from error


def fetch_html(url):
    payload, headers = fetch_bytes(url, "text/html", 8 * 1024 * 1024)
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


def first_post(page, listing_url, table):
    contexts = list(page.elements(css_class="board-list"))
    # The canonical URL may omit the title's page number. The listing stats still require page 1.
    if len(contexts) != 1 or not re.fullmatch(r"시세동향\s+(?:1\s*)?페이지", page_title(page)):
        raise DiscoveryError("Expected an official first listing page")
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
    if not count or len(bodies) != 1:
        raise DiscoveryError("Expected a listing table and a valid first-page post count")
    body = bodies[0]
    subjects = list(body.elements("td", css_class="td-subject"))
    if count[1] == "0":
        empty_cells = [cell.text() for cell in body.elements("td")]
        if subjects or empty_cells != ["게시물이 없습니다."]:
            raise DiscoveryError("Zero posts is inconsistent with the listing table")
        return None
    if not subjects:
        raise DiscoveryError("A nonempty listing has no subject row")
    anchor = next(subjects[0].elements("a"), None)
    if anchor is None:
        raise DiscoveryError("The first listing row has no post link")
    identity = board_link(anchor.attrs.get("href", ""), listing_url, detail=True)
    title = anchor.text()
    listed_on = trade_date(title)
    if not identity or identity[0] != table or listed_on is None:
        raise DiscoveryError("The first listing row does not identify a dated post on the verified board")
    return identity[1], title, listed_on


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
        raise DiscoveryError("Detail board or post ID does not match the first listing row")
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
        raise DiscoveryError("Detail title or trade date does not match the first listing row")
    if not has_priced_row(article):
        raise DiscoveryError("Detail view content has no numeric row under the expected price columns")


def discover(fetch=fetch_html):
    failures = []
    for label, source in (("official site search", SEARCH_URL), ("official homepage", HOME_URL)):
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
            listing_url = f"{BOARD_URL}?bo_table={table}"
            listing = PageParser(fetch(listing_url)).root
            if menu_boards(listing, listing_url) - {table}:
                raise DiscoveryError("Listing navigation points to another current board")
            row = first_post(listing, listing_url, table)
            if row is not None:
                post, title, listed_on = row
                detail_url = f"{listing_url}&wr_id={post}"
                detail = PageParser(fetch(detail_url)).root
                verify_detail(detail, detail_url, table, post, title, listed_on)
            LOG.info("Verified %s using %s", listing_url, label)
            return listing_url
        except DiscoveryError as error:
            LOG.info("%s failed: %s", label, error)
            failures.append(f"{label}: {error}")
    raise DiscoveryError("; ".join(failures))


def atomic_write(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary_path = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)


def update_board(path=None, *, fetch=fetch_html, now=lambda: dt.datetime.now(dt.timezone.utc)):
    listing_url = discover(fetch)
    checked_at = now().astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = (json.dumps({
        "schemaVersion": 1,
        "listingUrl": listing_url,
        "checkedAt": checked_at,
    }, indent=2) + "\n").encode("utf-8")
    if path is not None:
        atomic_write(path, payload)
    return payload


def fetch_public(url):
    payload, _ = fetch_bytes(url, "*/*", 4096)
    return payload


def verify_published(expected, *, fetch=fetch_public, pause=time.sleep):
    for attempt, delay in enumerate(PUBLIC_RETRY_DELAYS, start=1):
        if delay:
            pause(delay)
        try:
            if fetch(PUBLIC_URL) == expected:
                LOG.info("Anonymous public pointer matches the published file")
                return
            LOG.info("Public pointer attempt %d returned different bytes", attempt)
        except DiscoveryError as error:
            LOG.info("Public pointer attempt %d failed: %s", attempt, error)
    raise DiscoveryError(
        f"Anonymous public pointer did not match the published file after {len(PUBLIC_RETRY_DELAYS)} attempts"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    discovery = commands.add_parser("discover", help="Verify and print the current pointer")
    discovery.add_argument("--write", type=Path, help="Atomically replace this file on success")
    verification = commands.add_parser("verify", help="Compare a local pointer against public raw GitHub")
    verification.add_argument("--file", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.command == "discover":
            sys.stdout.buffer.write(update_board(args.write))
        else:
            verify_published(args.file.read_bytes())
    except (DiscoveryError, OSError) as error:
        LOG.error("Market board update failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
