import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from test_market import NOW, site_for as market_site
from test_update_board import BOARD, listing, menu
from update_board import (
    AccessDenied, DiscoveryError, HOME_URL, KST, SEARCH_URL, discover_for_cli, fetch_html, update_board,
)


def site_for(count, table="price2027", *args, **kwargs):
    site = market_site(count, table, *args, **kwargs)
    site.pages[HOME_URL] = menu(BOARD + table)
    return site


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pointer = self.root / "board.json"

    def files(self):
        return {p: p.read_bytes() for p in self.root.rglob("*.json")}

    def run_probe(self, site, moment=NOW, **options):
        return update_board(self.pointer, fetch=site, now=lambda: moment, probe=True, **options)

    def test_new_year_closure_keeps_last_session_without_contact_or_retimestamp(self):
        start = dt.datetime(2026, 12, 31, 9, 40, tzinfo=KST)
        site = site_for(2, "price2025", start.date())
        payload = self.run_probe(site, start)
        before = self.files()
        site.requests.clear()
        sent = []
        for day in (1, 2, 3):
            for hour, minute in ((8, 40), (17, 50)):
                at = dt.datetime(2027, 1, day, hour, minute, tzinfo=KST)
                self.assertEqual(self.run_probe(site, at.astimezone(dt.timezone.utc),
                                                on_listing=sent.extend), payload)
        self.assertEqual(site.requests, [])
        self.assertEqual(sent, [])
        self.assertEqual(self.files(), before)

    def test_closure_keeps_evening_refresh_manual_check_and_reopening(self):
        start = dt.datetime(2026, 12, 31, 9, 40, tzinfo=KST)
        site = site_for(2, "price2025", start.date())
        self.run_probe(site, start)
        before = self.files()
        site.pages[BOARD + "price2025"] = site.pages[SEARCH_URL] = AccessDenied("HTTP 403")
        for day, hour, probe in ((1, 10, False), (1, 18, True), (3, 20, True), (4, 8, True)):
            at = dt.datetime(2027, 1, day, hour, 30, tzinfo=KST)
            site.requests.clear()
            with self.assertRaises(AccessDenied):
                update_board(self.pointer, fetch=site, now=lambda: at, probe=probe)
            self.assertEqual(site.requests, [BOARD + "price2025" if probe else SEARCH_URL])
            self.assertEqual(self.files(), before)
        opening = dt.datetime(2027, 1, 4, 9, 40, tzinfo=KST)
        reopened = site_for(1, "price2027", opening.date())
        reopened.pages[BOARD + "price2025"] = menu(BOARD + "price2027")
        self.run_probe(reopened, opening)
        self.assertEqual(reopened.requests[:3], [BOARD + "price2025", HOME_URL, BOARD + "price2027"])
        self.assertEqual(json.loads((self.root / "market-index.json").read_bytes())
                         ["entries"][0]["tradeDate"], "2027-01-04")

    def test_evening_cli_defers_only_official_403_with_verified_closed_session(self):
        start = dt.datetime(2026, 12, 31, 9, 40, tzinfo=KST)
        saved = self.run_probe(site_for(2, "price2025", start.date()), start)
        before = self.files()
        sent = []

        def run(day, status=403, probe=True):
            at = dt.datetime(2027, 1, day, 20, 30, tzinfo=KST)
            error = HTTPError(HOME_URL, status, "refused", {}, None)
            with patch("update_board.build_opener") as opener, patch("update_board.time.sleep"):
                opener.return_value.open.side_effect = error
                try:
                    return discover_for_cli(self.pointer, probe=probe, on_listing=sent.extend,
                                            fetch=fetch_html, now=lambda: at)
                finally:
                    self.assertEqual(opener.return_value.open.call_count, 1)

        for day in (1, 2, 3):
            with self.assertLogs("update_board", level="WARNING") as logs:
                self.assertEqual(run(day), saved)
            self.assertIn("HTTP 403", logs.output[0])
        for day, status, probe in ((4, 403, True), (1, 403, False), (1, 401, True), (1, 429, True)):
            with self.assertRaises(AccessDenied):
                run(day, status, probe)
        self.assertEqual(self.files(), before)
        self.assertEqual(sent, [])
        (self.root / "prices/price2025/2.json").write_bytes(b"corrupt")
        with self.assertRaises(AccessDenied):
            run(1)
        self.run_probe(site_for(1, "price2025", dt.date(2026, 12, 30)), start)
        with self.assertRaises(AccessDenied):
            run(1)

    def test_evening_probe_revalidates_direct_board_when_menu_and_search_are_denied(self):
        start = dt.datetime(2026, 12, 31, 9, 40, 20, tzinfo=KST)
        site = site_for(2, "price2025", start.date())
        self.run_probe(site, start)
        site.requests.clear()
        site.pages[HOME_URL] = site.pages[SEARCH_URL] = AccessDenied("HTTP 403")
        at = dt.datetime(2027, 1, 1, 9, 30, tzinfo=dt.timezone.utc)
        sent = []
        self.run_probe(site, at, on_listing=sent.extend)
        self.assertEqual(site.requests[0], BOARD + "price2025")
        self.assertNotIn(HOME_URL, site.requests)
        self.assertIn(BOARD + "price2025&wr_id=2", site.requests)
        self.assertNotIn(SEARCH_URL, site.requests)
        latest = json.loads((self.root / "market-index.json").read_bytes())["entries"][0]
        self.assertEqual(latest["tradeDate"], "2026-12-31")
        self.assertEqual(latest["verifiedAt"], "2027-01-01T09:30:00Z")
        self.assertEqual(sent[0]["tradeDate"], "2026-12-31")

    def test_probe_uses_search_only_if_home_menu_is_unavailable_without_denial(self):
        site = site_for(1)
        site.pages[HOME_URL] = "<nav></nav>"
        self.run_probe(site)
        self.assertEqual(site.requests[:3], [HOME_URL, SEARCH_URL, BOARD + "price2027"])

    def test_closure_does_not_hide_missing_session_or_corrupt_cache(self):
        start = dt.datetime(2026, 12, 31, 9, 40, tzinfo=KST)
        at = dt.datetime(2027, 1, 1, 8, 40, tzinfo=KST)
        self.run_probe(site_for(1, "price2025", dt.date(2026, 12, 30)), start)
        site = site_for(2, "price2025", start.date())
        self.run_probe(site, at)
        target = self.root / "prices/price2025/2.json"
        saved = target.read_bytes()
        target.write_bytes(b"broken")
        self.run_probe(site, at)
        self.assertEqual(target.read_bytes(), saved)

    def test_same_korean_day_short_circuits_and_next_day_checks_just_official_listing(self):
        # KST Monday 00:01 and 23:59 are different UTC days.
        start = dt.datetime(2028, 1, 30, 15, 1, tzinfo=dt.timezone.utc)
        site = site_for(2)
        pointer = self.run_probe(site, start)
        before = self.files()
        site.requests.clear()
        self.assertEqual(self.run_probe(site, start + dt.timedelta(hours=23, minutes=58)), pointer)
        self.assertEqual(site.requests, [])
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_probe(site, start + dt.timedelta(hours=23, minutes=59)), pointer)
        self.assertEqual(site.requests, [BOARD + "price2027"])
        self.assertEqual(self.files(), before)

    def test_next_price_then_same_day_noop_and_manual_correction(self):
        self.run_probe(site_for(1, end=dt.date(2028, 1, 29)), NOW - dt.timedelta(hours=14))
        site = site_for(2)
        self.run_probe(site)
        before = self.files()
        self.assertEqual(json.loads((self.root / "market-index.json").read_bytes())
                         ["entries"][0]["tradeDate"], "2028-01-31")
        link = BOARD + "price2027&wr_id=2"
        site.pages[link] = site.pages[link].replace("9,000", "8,000")
        self.run_probe(site, NOW + dt.timedelta(minutes=5))
        self.assertEqual(self.files(), before)
        update_board(self.pointer, fetch=site, now=lambda: NOW + dt.timedelta(minutes=7))
        self.assertIn(b'8,000', (self.root / "prices/price2027/2.json").read_bytes())

    def test_cannot_skip_corrupt_local_price(self):
        site = site_for(1)
        self.run_probe(site)
        saved = self.files()
        target = self.root / "prices/price2027/1.json"
        target.write_bytes(b"corrupt")
        self.run_probe(site)
        self.assertEqual(self.files(), saved)

    def test_no_publication_on_future_or_older_first_row_or_access_denial(self):
        site = site_for(2)
        self.run_probe(site)
        saved = self.files()
        tomorrow = NOW + dt.timedelta(days=1, minutes=-5)
        for day in (dt.date(2028, 2, 2), dt.date(2028, 1, 29)):
            with self.subTest(day=day), self.assertRaises(DiscoveryError):
                self.run_probe(site_for(2, end=day), tomorrow)
            self.assertEqual(self.files(), saved)
        site.requests.clear()
        site.pages[BOARD + "price2027"] = AccessDenied("HTTP 403")
        with self.assertRaises(AccessDenied):
            self.run_probe(site, tomorrow)
        self.assertEqual(site.requests, [BOARD + "price2027"])
        self.assertEqual(self.files(), saved)

    def test_keepalive_rechecks_before_expiry_once(self):
        site = site_for(2)
        pointer = self.run_probe(site)
        tomorrow = NOW + dt.timedelta(hours=24)
        site.requests.clear()
        renewed = self.run_probe(site, tomorrow)
        self.assertNotEqual(renewed, pointer)
        self.assertIn(BOARD + "price2027&wr_id=2", site.requests)
        site.requests.clear()
        self.assertEqual(self.run_probe(site, tomorrow + dt.timedelta(minutes=5)), renewed)
        self.assertEqual(site.requests, [BOARD + "price2027"])

    def test_new_year_board_discovered_from_changed_menu(self):
        old = site_for(2)
        self.run_probe(old)
        new = site_for(1, "price_2028", end=dt.date(2028, 2, 1))
        new.pages[BOARD + "price2027"] = old.pages[BOARD + "price2027"] + menu(BOARD + "price_2028")
        pointer = self.run_probe(new, NOW + dt.timedelta(hours=15))
        self.assertEqual(json.loads(pointer)["listingUrl"], BOARD + "price_2028")

    def test_empty_new_board_reuses_recent_predecessor_without_frequent_commits(self):
        self.run_probe(site_for(2))
        site = site_for(1, "price_2028")
        site.pages[BOARD + "price_2028"] = listing(
            "price_2028", "<tr><td>게시물이 없습니다.</td></tr>", "0")
        update_board(self.pointer, fetch=site, now=lambda: NOW)
        before = self.files()
        site.requests.clear()
        self.run_probe(site, NOW + dt.timedelta(minutes=5))
        self.assertEqual(site.requests, [BOARD + "price_2028"])
        self.assertEqual(self.files(), before)

    def test_listing_can_be_delivered_before_price_sheet_is_ready(self):
        old = site_for(1, end=dt.date(2028, 1, 29))
        self.run_probe(old)
        before = self.files()
        site = site_for(2)
        site.pages[BOARD + "price2027&wr_id=2"] = "<p>준비 중</p>"
        sent = []
        with self.assertRaises(DiscoveryError):
            self.run_probe(site, on_listing=sent.extend)
        self.assertEqual(self.files(), before)
        self.assertEqual(sent[0], {"boTable": "price2027", "wrId": "2", "tradeDate": "2028-01-31",
                                   "title": "2028년 01월 31일 공판장 시세표"})
