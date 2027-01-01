import datetime as dt
import json
import tempfile
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from pathlib import Path

from update_board import (
    DiscoveryError,
    HOME_URL,
    PUBLIC_URL,
    SEARCH_URL,
    discover,
    fetch_bytes,
    update_board,
    verify_published,
)

BOARD = "https://adnacf.co.kr/web/bbs/board.php?bo_table="
ROW_TITLE = "2028년 1월 3일 공판장 시세표"


def menu(href):
    return f'<nav><a href="{href}">시세<span>동향</span></a></nav>'


def search(href):
    return (
        "<title>전체검색 결과 | 안동농협 농산물공판장</title>"
        + menu(href)
        + '<section><a href="./board.php?bo_table=price&amp;wr_id=7">예전 공판장 시세표</a>'
        + '<a href="./board.php?bo_table=price2025&amp;wr_id=42">이전 공판장 시세표</a></section>'
    )


def listing(table, body, total="1", page="1"):
    return (
        f"<title>시세동향 {page} 페이지 | 안동농협 농산물공판장</title>"
        '<div class="board-list"><div class="board-info">'
        f'<span>Total {total}건</span> {page} 페이지</div>'
        f'<table><tbody>{body}</tbody></table></div>'
        f'<input type="hidden" name="bo_table" value="{table}">'
    )


def row(href, title=ROW_TITLE):
    return f'<tr><td class="td-subject"><a href="{href}">{title}</a></td></tr>'


PRICE_TABLE = (
    '<table><tbody><tr><th>최고가</th><th>최저가</th><th>평균가</th></tr>'
    '<tr><td>1000</td><td>700</td><td>850</td></tr></tbody></table>'
)


def detail(href, title=ROW_TITLE, *, heading="h4", content=None):
    if content is None:
        content = f'<div class="view-content">{PRICE_TABLE}</div>'
    return (
        f'<meta property="og:url" content="{href}">'
        f'<article class="board-view"><div class="headline"><{heading}>{title}</{heading}></div>'
        f'{content}</article>'
    )


class FixtureSite:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def __call__(self, url):
        self.requests.append(url)
        if url not in self.pages:
            raise AssertionError(f"Unexpected fetch {url}")
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("update_board.CLOSED_SESSIONS", {dt.date(2027, 1, d) for d in (1, 2, 3)}))

    def test_official_search_discovers_2027_then_2028_with_reused_post_id(self):
        for table in ("price2027", "price_2028"):
            with self.subTest(table=table):
                table_url = BOARD + table
                post_url = table_url + "&wr_id=42"
                html_post_url = post_url.replace("&", "&amp;")
                site = FixtureSite({
                    SEARCH_URL: search(f"./board.php?bo_table={table}"),
                    table_url: listing(table, row(html_post_url)),
                    post_url: detail(html_post_url),
                })

                self.assertEqual(discover(site), table_url)
                self.assertEqual(site.requests, [SEARCH_URL, table_url, post_url])

    def test_normalizes_official_http_links_to_https(self):
        table_url = BOARD + "price2027"
        post_url = table_url + "&wr_id=42"
        insecure_list = table_url.replace("https://", "http://")
        insecure_post = post_url.replace("https://", "http://").replace("&", "&amp;")
        site = FixtureSite({
            SEARCH_URL: search(insecure_list + "&amp;page=1"),
            table_url: listing("price2027", row(insecure_post + "&amp;page=1")),
            post_url: detail(insecure_post),
        })

        self.assertEqual(discover(site), table_url)
        self.assertEqual(site.requests, [SEARCH_URL, table_url, post_url])

    def test_search_failure_falls_back_to_home(self):
        table_url = BOARD + "price2027"
        site = FixtureSite({
            SEARCH_URL: DiscoveryError("HTTP 503"),
            HOME_URL: menu("./bbs/board.php?bo_table=price2027"),
            table_url: listing("price2027", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        self.assertEqual(discover(site), table_url)
        self.assertEqual(site.requests, [SEARCH_URL, HOME_URL, table_url])

    def test_search_timeout_falls_back_to_canonical_listing_with_unnumbered_title(self):
        table = "price2025"
        table_url = BOARD + table
        post_url = table_url + "&wr_id=622"
        html_post_url = post_url.replace("&", "&amp;")
        date_title = "2026년 12월 17일(목) 공판장 시세표"
        first_page_html = listing(table, row(html_post_url, date_title), "589").replace(
            "<title>시세동향 1 페이지", "<title>시세동향  페이지", 1
        )
        site = FixtureSite({
            SEARCH_URL: DiscoveryError("HTTP request failed"),
            HOME_URL: menu(f"./bbs/board.php?bo_table={table}"),
            table_url: first_page_html,
            post_url: detail(html_post_url, date_title),
        })
        self.assertEqual(json.loads(update_board(fetch=site, now=lambda: dt.datetime(2028, 1, 3, 0, 30, tzinfo=dt.timezone.utc)))["listingUrl"], table_url)
        self.assertEqual(site.requests, [SEARCH_URL, HOME_URL, table_url, post_url])

    def test_invalid_search_candidates_fall_back_to_home(self):
        table_url = BOARD + "price2027"
        for unsafe in (
            "https://elsewhere.test/web/bbs/board.php?bo_table=price2028",
            "https://adnacf.co.kr.elsewhere.test/web/bbs/board.php?bo_table=price2028",
            "https://user@adnacf.co.kr/web/bbs/board.php?bo_table=price2028",
            "https://adnacf.co.kr:9443/web/bbs/board.php?bo_table=price2028",
            "http://elsewhere.test/web/bbs/board.php?bo_table=price2028",
            "/bbs/board.php?bo_table=price2028",
            "./board.php?bo_table=price2028&amp;wr_id=1",
            "./board.php?bo_table=price2028&amp;page=2",
            "./board.php?bo_table=price2028&amp;bo_table=price2027",
            "./board.php?bo_table=price2028&amp;stx=filter",
            "./board.php?bo_table=price2028#fragment",
            "./board.php?bo_table=price",
        ):
            with self.subTest(unsafe=unsafe):
                site = FixtureSite({
                    SEARCH_URL: search(unsafe),
                    HOME_URL: menu("./bbs/board.php?bo_table=price2027"),
                    table_url: listing("price2027", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
                })
                self.assertEqual(discover(site), table_url)
                self.assertEqual(site.requests, [SEARCH_URL, HOME_URL, table_url])

    def test_explicit_empty_listing_is_accepted_without_detail(self):
        table_url = BOARD + "price2028"
        site = FixtureSite({
            SEARCH_URL: search(table_url),
            table_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        self.assertEqual(discover(site), table_url)
        self.assertEqual(site.requests, [SEARCH_URL, table_url])

    def test_malformed_search_is_not_used_even_if_it_contains_a_menu(self):
        table_url = BOARD + "price2028"
        site = FixtureSite({SEARCH_URL: menu(table_url), HOME_URL: "<title>Homepage</title>"})
        with self.assertRaises(DiscoveryError):
            discover(site)
        self.assertEqual(site.requests, [SEARCH_URL, HOME_URL])

    def test_ambiguous_search_menu_is_not_used(self):
        first_url = BOARD + "price2027"
        second_url = BOARD + "price2028"
        site = FixtureSite({
            SEARCH_URL: search(first_url) + menu(second_url),
            HOME_URL: menu(second_url),
            second_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        self.assertEqual(discover(site), second_url)
        self.assertEqual(site.requests, [SEARCH_URL, HOME_URL, second_url])

    def test_home_can_recover_from_a_stale_search_result(self):
        old_url = BOARD + "price2027"
        current_url = BOARD + "price2028"
        site = FixtureSite({
            SEARCH_URL: search(old_url),
            HOME_URL: menu(current_url),
            old_url: "<title>오류안내 페이지</title>",
            current_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        self.assertEqual(discover(site), current_url)
        self.assertEqual(site.requests, [SEARCH_URL, old_url, HOME_URL, current_url])

    def test_listing_navigation_detects_old_but_still_valid_search_board(self):
        old_url = BOARD + "price2027"
        current_url = BOARD + "price2028"
        old_post = old_url + "&wr_id=42"
        site = FixtureSite({
            SEARCH_URL: search(old_url),
            HOME_URL: menu(current_url),
            old_url: listing("price2027", row(old_post.replace("&", "&amp;"))) + menu(current_url),
            old_post: detail(old_post.replace("&", "&amp;")),
            current_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        self.assertEqual(discover(site), current_url)
        self.assertEqual(site.requests, [SEARCH_URL, old_url, HOME_URL, current_url])

    def test_invalid_listing_never_overwrites_last_good_file(self):
        table_url = BOARD + "price2028"
        valid_row = row("./board.php?bo_table=price2028&amp;wr_id=42")
        for invalid in (
            "<title>오류안내 페이지</title>",
            "<div>Total 0건</div>",
            listing("price2028", "", "0"),
            listing("price2028", valid_row, "0"),
            listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>'),
            listing("price2028", valid_row, "1,"),
            listing("price2027", valid_row),
            listing("price2028", valid_row, page="2"),
            listing("price2028", valid_row, page="2").replace(
                "<title>시세동향 2 페이지", "<title>시세동향 페이지", 1
            ),
            listing("price2028", row("./board.php?bo_table=price2027&amp;wr_id=42")),
            listing("price2028", row("https://elsewhere.test/web/bbs/board.php?bo_table=price2028&amp;wr_id=42")),
            listing("price2028", row("./board.php?bo_table=price2028&amp;wr_id=0")),
            listing("price2028", row("./board.php?bo_table=price2028&amp;wr_id=42&amp;wr_id=43")),
            DiscoveryError("HTTP redirect rejected"),
        ):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "board.json"
                previous = b'{"schemaVersion":1,"listingUrl":"https://adnacf.co.kr/web/bbs/board.php?bo_table=price2027","checkedAt":"2027-12-30T03:17:00Z"}\n'
                path.write_bytes(previous)
                site = FixtureSite({
                    SEARCH_URL: search(table_url),
                    HOME_URL: menu(table_url),
                    table_url: invalid,
                })

                with self.assertRaises(DiscoveryError):
                    update_board(path, fetch=site, now=lambda: dt.datetime(2028, 1, 3, 0, 30, tzinfo=dt.timezone.utc))

                self.assertEqual(path.read_bytes(), previous)

    def test_detail_has_to_match_board_id_and_row_title(self):
        table_url = BOARD + "price2028"
        post_url = table_url + "&wr_id=42"
        html_post_url = post_url.replace("&", "&amp;")
        for invalid in (
            detail(BOARD + "price2027&amp;wr_id=42"),
            detail(table_url + "&amp;wr_id=43"),
            detail(html_post_url, "다른 게시물 제목"),
            detail(html_post_url.replace("adnacf.co.kr", "elsewhere.test")),
            f'<meta property="og:url" content="{html_post_url}"><h4>{ROW_TITLE}</h4>',
            DiscoveryError("HTTP redirect rejected"),
        ):
            with self.subTest(invalid=invalid):
                site = FixtureSite({
                    SEARCH_URL: search(table_url),
                    HOME_URL: menu(table_url),
                    table_url: listing("price2028", row(html_post_url)),
                    post_url: invalid,
                })
                with self.assertRaises(DiscoveryError):
                    discover(site)

    def test_ellipsized_listing_title_can_match_its_full_detail_title(self):
        table_url = BOARD + "price2028"
        post_url = table_url + "&wr_id=42"
        html_post_url = post_url.replace("&", "&amp;")
        site = FixtureSite({
            SEARCH_URL: search(table_url),
            table_url: listing("price2028", row(html_post_url, "2028년 1월 3일 공판장…")),
            post_url: detail(html_post_url),
        })
        self.assertEqual(discover(site), table_url)

    def test_detail_accepts_h5_in_the_article_headline(self):
        table_url = BOARD + "price2028"
        post_url = table_url + "&wr_id=42"
        html_post_url = post_url.replace("&", "&amp;")
        post_html = detail(html_post_url, heading="h5").replace(
            '<article class="board-view">', '<article class="board-view"><h4>메뉴</h4>'
        )
        site = FixtureSite({
            SEARCH_URL: search(table_url),
            table_url: listing("price2028", row(html_post_url)),
            post_url: post_html,
        })
        self.assertEqual(discover(site), table_url)

    def test_matching_titles_require_complete_valid_dates(self):
        table_url = BOARD + "price2028"
        post_url = table_url + "&wr_id=42"
        html_post_url = post_url.replace("&", "&amp;")
        for listing_title, post_title in (
            ("공판장 시세표", "공판장 시세표"),
            ("2028년 2월 30일 공판장 시세표", "2028년 2월 30일 공판장 시세표"),
            ("2028년 1월…", ROW_TITLE),
            ("2028년 1월 3…", "2028년 1월 30일 공판장 시세표"),
            ("2028년 1월 3일 공판장…", "2028년 1월 4일 공판장 시세표"),
        ):
            with self.subTest(listing_title=listing_title, post_title=post_title):
                site = FixtureSite({
                    SEARCH_URL: search(table_url),
                    HOME_URL: menu(table_url),
                    table_url: listing("price2028", row(html_post_url, listing_title)),
                    post_url: detail(html_post_url, post_title),
                })
                with self.assertRaises(DiscoveryError):
                    discover(site)

    def test_detail_requires_price_columns_in_the_article_view_content(self):
        table_url = BOARD + "price2028"
        post_url = table_url + "&wr_id=42"
        html_post_url = post_url.replace("&", "&amp;")
        for content in (
            '<section>합성 안내문</section>',
            '<div class="view-content"><table><tr><th>최고가</th><th>항목</th></tr></table></div>',
            f'<div class="aside">{PRICE_TABLE}</div>',
            '<div class="view-content">최고가 최저가 평균가</div>',
            '<div class="view-content"><table><tr><th>최고가</th><th>최저가</th>'
            '<th>평균가</th></tr></table></div>',
            '<div class="view-content"><table><tr><th>수량</th><th>최고가</th>'
            '<th>최저가</th><th>평균가</th></tr>'
            '<tr><td>10</td><td>없음</td><td>없음</td><td>없음</td></tr></table></div>',
        ):
            with self.subTest(content=content):
                site = FixtureSite({
                    SEARCH_URL: search(table_url),
                    HOME_URL: menu(table_url),
                    table_url: listing("price2028", row(html_post_url)),
                    post_url: detail(html_post_url, content=content),
                })
                with self.assertRaises(DiscoveryError):
                    discover(site)

    def test_success_refreshes_utc_timestamp_even_when_board_stays_the_same(self):
        table_url = BOARD + "price2028"
        site = FixtureSite({
            SEARCH_URL: search(table_url),
            table_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "board.json"
            timestamp = dt.datetime(2028, 1, 3, 12, 17, 9, 432000, tzinfo=dt.timezone(dt.timedelta(hours=9)))
            update_board(path, fetch=site, now=lambda: timestamp)
            written = update_board(path, fetch=site, now=lambda: timestamp + dt.timedelta(days=1))

            self.assertEqual(path.read_bytes(), written)
            self.assertEqual(json.loads(written), {
                "schemaVersion": 1,
                "listingUrl": "https://adnacf.co.kr/web/bbs/board.php?bo_table=price2028",
                "checkedAt": "2028-01-04T03:17:09Z",
            })

    def test_preview_returns_candidate_without_writing_a_file(self):
        table_url = BOARD + "price2028"
        site = FixtureSite({
            SEARCH_URL: search(table_url),
            table_url: listing("price2028", '<tr><td>게시물이 없습니다.</td></tr>', "0"),
        })
        path = Path("board.json")
        before = path.read_bytes() if path.exists() else None
        self.assertEqual(json.loads(update_board(fetch=site, now=lambda: dt.datetime(2028, 1, 3, 0, 30, tzinfo=dt.timezone.utc)))["listingUrl"], table_url)
        self.assertEqual(path.read_bytes() if path.exists() else None, before)


class TransportTests(unittest.TestCase):
    def test_http_redirect_never_fetches_the_destination(self):
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                self.send_response(302 if self.path == "/start" else 200)
                if self.path == "/start":
                    self.send_header("Location", "/target")
                self.end_headers()

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/start"
                with self.assertRaises(DiscoveryError):
                    fetch_bytes(url, "text/html", 4096)
            finally:
                server.shutdown()
                worker.join()

        self.assertEqual(paths, ["/start"])


class PublicationTests(unittest.TestCase):
    def test_raw_verifier_retries_stale_content_then_accepts_exact_bytes(self):
        attempts = []
        delays = []

        def fetch(url):
            attempts.append(url)
            return b"old" if len(attempts) < 3 else b"expected"

        verify_published(b"expected", fetch=fetch, pause=delays.append)
        self.assertEqual(attempts, [PUBLIC_URL] * 3)
        self.assertEqual(len(delays), 2)

    def test_raw_verifier_reports_bounded_failure(self):
        calls = []
        delays = []

        def fetch(url):
            calls.append(url)
            raise DiscoveryError("HTTP 404")

        with self.assertRaises(DiscoveryError):
            verify_published(b"expected", fetch=fetch, pause=delays.append)
        self.assertEqual(calls, [PUBLIC_URL] * 13)
        self.assertEqual(sum(delays), 300)


if __name__ == "__main__":
    unittest.main()
