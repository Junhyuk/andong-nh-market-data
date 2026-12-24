import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from test_market import NOW, site_for
from test_update_board import BOARD, listing, menu
from update_board import AccessDenied, DiscoveryError, update_board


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
