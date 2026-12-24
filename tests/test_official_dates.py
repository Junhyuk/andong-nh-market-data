import datetime as dt
import io
import json
import unittest
from unittest.mock import patch

from test_market import NOW, site_for
from test_update_board import BOARD, FixtureSite, detail, listing, menu, row, search
from update_board import (
    DATE_INGEST_URL, DiscoveryError, SEARCH_URL, archive_dates, send_dates, verify_calendar,
)


class Response(io.BytesIO):
    status = 200

    def geturl(self):
        return DATE_INGEST_URL


class CalendarTests(unittest.TestCase):
    def test_collects_every_page_and_follows_only_official_2025_plus_links(self):
        site = site_for(33, "price_2028")
        link = BOARD + "price_2028"
        old = BOARD + "price2025"
        site.pages[link] += (f'<a href="{old}">2025~2026</a>'
                             f'<a href="{BOARD}price2023">2023~2024</a>'
                             '<a href="https://other.example/web/bbs/board.php?bo_table=price2025">2025</a>')
        archive = site_for(2, "price2025", end=dt.date(2026, 12, 24))
        site.pages[old] = menu(link) + archive.pages[old]
        entries = archive_dates(site, NOW.date())
        self.assertEqual(len(entries), 35)
        self.assertEqual(site.requests, [SEARCH_URL, link, link + "&page=2", link + "&page=3", old])
        self.assertEqual(entries[-1]["boTable"], "price2025")
        self.assertNotIn("PRIVATE", json.dumps(entries))

    def test_unstable_listing_and_future_date_must_not_be_sent(self):
        for failure in ("missing", "duplicate", "future"):
            site = site_for(16)
            page = BOARD + "price2027&page=2"
            if failure == "missing":
                site.pages[page] = site.pages[page].replace("Total 16건", "Total 15건")
            elif failure == "duplicate":
                site.pages[page] = site.pages[page].replace("wr_id=1&", "wr_id=2&")
            else:
                site = site_for(1, end=dt.date(2028, 2, 1))
            with self.subTest(failure=failure), self.assertRaises(DiscoveryError):
                archive_dates(site, NOW.date())

    def test_post_321_date_requires_matching_original_sheet(self):
        title = "2025년 12월 25일(금) 공판장 시세표"
        url = BOARD + "price2025"
        link = url + "&wr_id=321"
        site = FixtureSite({SEARCH_URL: search(url), url: listing("price2025", row(link, title)),
                            link: detail(link, title)})
        with self.assertRaises(DiscoveryError):
            archive_dates(site, NOW.date())
        site.pages[link] = site.pages[link].replace("<table>", "<table><tr><td>2025년 12월 26</td></tr>")
        self.assertEqual(archive_dates(site, NOW.date()), [
            {"boTable": "price2025", "wrId": "321", "tradeDate": "2025-12-26", "title": title}])

    @patch.dict("os.environ", {"ANDONG_DATE_INGEST_TOKEN": "test-credential"})
    @patch("update_board.build_opener")
    def test_fixed_destination_nonforwarding_auth_bounded_batches_and_ack(self, opener):
        entries = archive_dates(site_for(102), NOW.date())
        seen = []

        def respond(request, timeout):
            self.assertEqual(request.full_url, DATE_INGEST_URL)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("User-agent"), "AndongMarketBoardPointer/1.0")
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(request.get_header("Authorization"), "Bearer test-credential")
            body = json.loads(request.data)
            self.assertEqual(body["schemaVersion"], 1)
            self.assertEqual(body["checkedAt"], "2028-01-31T03:17:00Z")
            seen.extend(body["entries"])
            return Response(json.dumps({"ok": True, "accepted": len(body["entries"])}).encode())

        opener.return_value.open.side_effect = respond
        send_dates(entries, now=lambda: NOW)
        self.assertEqual(seen, entries)
        self.assertEqual(opener.return_value.open.call_count, 2)
        opener.return_value.open.side_effect = lambda *a, **kw: Response(b'{"ok":true,"accepted":0}')
        with self.assertRaises(DiscoveryError):
            send_dates(entries, now=lambda: NOW)

    def test_daily_check_repairs_missing_worker_record_only_from_live_listing(self):
        site = site_for(2)
        entries = archive_dates(site, NOW.date())
        site.requests.clear()
        published = {key: entries[0][key] for key in ("boTable", "wrId", "tradeDate")}
        calendar = []

        def read(url):
            return json.dumps({"schemaVersion": 1, "entries": calendar}).encode()

        verify_calendar([published], fetch=site, get=read, send=calendar.extend, today=NOW.date())
        self.assertEqual(calendar, entries)
        self.assertEqual(site.requests, [BOARD + "price2027"])
        site.requests.clear()
        verify_calendar([published], fetch=site, get=read, send=calendar.extend, today=NOW.date())
        self.assertEqual(site.requests, [])
        calendar.clear()
        stale = site_for(1, end=dt.date(2028, 1, 29))
        with self.assertRaises(DiscoveryError):
            verify_calendar([published], fetch=stale, get=read, send=calendar.extend, today=NOW.date())
        self.assertEqual(calendar, [])
