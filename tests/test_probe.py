import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_market import NOW, site_for as market_site
from test_update_board import BOARD, listing, menu
from update_board import (
    AccessDenied, DiscoveryError, HOME_URL, KST, SEARCH_URL, main, update_board,
)


def site_for(count, table="price2027", *args, **kwargs):
    site = market_site(count, table, *args, **kwargs)
    site.pages[HOME_URL] = menu(BOARD + table)
    return site


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("update_board.CLOSED_SESSIONS", {dt.date(2027, 1, d) for d in (1, 2, 3)}))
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
        for day in (1, 2, 3, 10):
            for hour, minute in ((0, 0), (9, 30), (17, 50), (18, 30), (20, 30), (23, 59)):
                at = dt.datetime(2027, 1, day, hour, minute, tzinfo=KST)
                self.assertEqual(self.run_probe(site, at.astimezone(dt.timezone.utc),
                                                on_listing=sent.extend), payload)
        self.assertEqual(site.requests, [])
        self.assertEqual(sent, [])
        self.assertEqual(self.files(), before)

    def test_closed_cli_never_contacts_origin_calendar_or_public_mirror(self):
        with patch("update_board.update_board") as discover, \
                patch("update_board.archive_dates") as archive, \
                patch("update_board.verify_published") as verify:
            for cmd in (["discover", "--probe", "--sync-dates", "--write", str(self.pointer)],
                        ["discover"], ["verify", "--file", str(self.pointer), "--check-dates"],
                        ["dates-only"]):
                with patch("sys.argv", ["update_board.py", *cmd]):
                    for d in (1, 2, 3, 10):
                        at = dt.datetime(2027, 1, d, 20, 30, tzinfo=KST)
                        self.assertEqual(main(now=at.astimezone(dt.timezone.utc)), 0)
            for op in (discover, archive, verify):
                op.assert_not_called()
        self.assertEqual(self.files(), {})

    def test_first_eligible_second_kst(self):
        start = dt.datetime(2027, 1, 4, 0, 30, tzinfo=dt.timezone.utc)
        site = site_for(1, end=start.date())
        early = start - dt.timedelta(seconds=1)
        self.run_probe(site, early)
        self.assertEqual(site.requests, [])
        with patch("sys.argv", ["update_board.py", "dates-only"]), patch("update_board.archive_dates") as op:
            self.assertEqual(main(now=early), 0)
            op.assert_not_called()
        self.run_probe(site, start)
        self.assertTrue(site.requests)

    def test_reopening_resumes_and_detects_board_change(self):
        start = dt.datetime(2026, 12, 31, 9, 40, tzinfo=KST)
        site = site_for(2, "price2025", start.date())
        self.run_probe(site, start)
        before = self.files()
        site.requests.clear()
        site.pages[BOARD + "price2025"] = AccessDenied("HTTP 403")
        with self.assertRaises(AccessDenied):
            self.run_probe(site, dt.datetime(2027, 1, 4, 9, 30, tzinfo=KST))
        self.assertEqual(site.requests, [BOARD + "price2025"])
        self.assertEqual(self.files(), before)
        opening = dt.datetime(2027, 1, 4, 9, 40, tzinfo=KST)
        reopened = site_for(1, "price2027", opening.date())
        reopened.pages[BOARD + "price2025"] = menu(BOARD + "price2027")
        self.run_probe(reopened, opening)
        self.assertEqual(reopened.requests[:3], [BOARD + "price2025", HOME_URL, BOARD + "price2027"])
        self.assertEqual(json.loads((self.root / "market-index.json").read_bytes())
                         ["entries"][0]["tradeDate"], "2027-01-04")

    def test_open_day_evening_probe_revalidates_direct_board_when_menu_and_search_are_denied(self):
        start = dt.datetime(2026, 12, 31, 9, 40, 20, tzinfo=KST)
        site = site_for(2, "price2025", start.date())
        self.run_probe(site, start)
        site.requests.clear()
        site.pages[BOARD + "price2025"] += menu(BOARD + "price2025")
        site.pages[HOME_URL] = site.pages[SEARCH_URL] = AccessDenied("HTTP 403")
        at = dt.datetime(2027, 1, 4, 9, 30, tzinfo=dt.timezone.utc)
        sent = []
        self.run_probe(site, at, on_listing=sent.extend)
        self.assertEqual(site.requests[0], BOARD + "price2025")
        self.assertNotIn(HOME_URL, site.requests)
        self.assertIn(BOARD + "price2025&wr_id=2", site.requests)
        self.assertNotIn(SEARCH_URL, site.requests)
        latest = json.loads((self.root / "market-index.json").read_bytes())["entries"][0]
        self.assertEqual(latest["tradeDate"], "2026-12-31")
        self.assertEqual(latest["verifiedAt"], "2027-01-04T09:30:00Z")
        self.assertEqual(sent[0]["tradeDate"], "2026-12-31")

    def test_probe_uses_search_only_if_home_menu_is_unavailable_without_denial(self):
        site = site_for(1)
        site.pages[HOME_URL] = "<nav></nav>"
        self.run_probe(site)
        self.assertEqual(site.requests[:3], [HOME_URL, SEARCH_URL, BOARD + "price2027"])

    def test_closed_even_with_missing_or_corrupt_cache_repair_only_on_reopening(self):
        site = site_for(2, "price2025", dt.date(2026, 12, 31))
        closed = dt.datetime(2026, 12, 31, 15, tzinfo=dt.timezone.utc)
        self.run_probe(site, closed)
        self.assertEqual(site.requests, [])
        self.assertEqual(self.files(), {})
        self.run_probe(site, closed - dt.timedelta(seconds=1))
        target = self.root / "prices/price2025/2.json"
        saved = target.read_bytes()
        target.write_bytes(b"broken")
        site.requests.clear()
        self.run_probe(site, closed)
        self.assertEqual(site.requests, [])
        self.assertEqual(target.read_bytes(), b"broken")
        self.run_probe(site, dt.datetime(2027, 1, 4, 9, 30, tzinfo=KST))
        self.assertEqual(target.read_bytes(), saved)

    def test_same_korean_day_short_circuits_and_next_day_checks_just_official_listing(self):
        # Just under 24 hours old when the following session opens.
        start = dt.datetime(2028, 1, 31, 0, 31, tzinfo=dt.timezone.utc)
        site = site_for(2)
        pointer = self.run_probe(site, start)
        before = self.files()
        site.requests.clear()
        self.assertEqual(self.run_probe(site, start + dt.timedelta(hours=14, minutes=28)), pointer)
        self.assertEqual(site.requests, [])
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_probe(site, start + dt.timedelta(hours=23, minutes=59)), pointer)
        self.assertEqual(site.requests, [BOARD + "price2027"])
        self.assertEqual(self.files(), before)

    def test_next_price_then_same_day_noop_and_manual_correction(self):
        self.run_probe(site_for(1, end=dt.date(2028, 1, 29)), NOW - dt.timedelta(days=2))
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
        pointer = self.run_probe(new, NOW + dt.timedelta(hours=22))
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
