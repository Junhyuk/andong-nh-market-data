import datetime as dt
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from test_update_board import BOARD, FixtureSite, detail, listing, row, search
from update_board import AccessDenied, DiscoveryError, PUBLIC_URL, SEARCH_URL, update_board, verify_published


CURRENT = """
<div class="view-content"><p>PRIVATE: unrelated content</p>
<table><tr><th>품종명</th><th>등급(크기)</th><th>중량</th><th>수량</th>
<th>최고가</th><th>최저가</th><th>평균가</th></tr>
<tr><td rowspan="2">미안마</td><td>특3</td><td>20</td><td>8</td>
<td>10,000</td><td>5,000</td><td>9,000</td></tr>
<tr><td>특4</td><td>20</td><td>1,011</td><td>7,000</td>
<td>6,000</td><td>6,500</td></tr>
</table></div>"""
LEGACY = """
<div class="view-content"><table>
<tr><th>품목명</th><th>품종명</th><th>등급</th><th>크기</th>
<th>중량</th><th>수량</th><th>최고가</th><th>최저가</th><th>평균가</th></tr>
<tr><td>배</td><td>신고</td><td>상</td><td>대</td><td>7.5</td><td>6</td>
<td>4,000</td><td>1,500</td><td>2,500</td></tr>
<tr><td></td><td></td><td>상</td><td>중</td><td>7.5</td><td>5</td>
<td>3,000</td><td>1,000</td><td>2,000</td></tr>
</table></div>"""
NOW = dt.datetime(2028, 1, 31, 3, 17, tzinfo=dt.timezone.utc)


def site_for(count, table="price2027", end=NOW.date(), dates=None):
    url = BOARD + table
    pages = {SEARCH_URL: search(url)}
    day = end
    for offset in range(0, count, 15):
        subjects = []
        page = offset // 15 + 1
        for index in range(offset, min(offset + 15, count)):
            if dates is not None:
                day = dates[index]
            elif day.weekday() == 6:
                day -= dt.timedelta(days=1)
            title = day.strftime("%Y년 %m월 %d일 공판장 시세표")
            day -= dt.timedelta(days=1)
            link = f"{url}&wr_id={count - index}"
            subjects.append(row(f"{link}&page={page}", title).replace(
                "</tr>", '<td class="td-subject">PRIVATE: user</td></tr>'))
            pages[link] = detail(link, title, content=CURRENT if index != 1 else LEGACY)
        pages[url if page == 1 else f"{url}&page={page}"] = listing(
            table, "".join(subjects), str(count), str(page))
    return FixtureSite(pages)


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("update_board.CLOSED_SESSIONS", {dt.date(2027, 1, d) for d in (1, 2, 3)}))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.board = self.root / "board.json"
        self.index = self.root / "market-index.json"
        self.prices = self.root / "prices" / "price2027"

    def publish(self, site):
        update_board(self.board, fetch=site, now=lambda: NOW)
        self.assertTrue(self.index.exists(), "Successful publication must include an index")
        return json.loads(self.index.read_bytes())

    def test_publication_contains_only_price_facts_and_matching_hashes(self):
        index = self.publish(site_for(2))
        self.assertEqual(json.loads(self.board.read_bytes()), {
            "schemaVersion": 1, "listingUrl": BOARD + "price2027", "checkedAt": "2028-01-31T03:17:00Z",
        })
        entries = []
        for post, date, rows in [
            ("2", "2028-01-31", [
                ["", "미안마", "특3", "", "20", "8", "10,000", "5,000", "9,000"],
                ["", "미안마", "특4", "", "20", "1,011", "7,000", "6,000", "6,500"],
            ]),
            ("1", "2028-01-29", [
                ["배", "신고", "상", "대", "7.5", "6", "4,000", "1,500", "2,500"],
                ["배", "신고", "상", "중", "7.5", "5", "3,000", "1,000", "2,000"],
            ]),
        ]:
            data = (self.prices / f"{post}.json").read_bytes()
            identity = {"boTable": "price2027", "wrId": post, "tradeDate": date}
            self.assertEqual(json.loads(data), {"schemaVersion": 1, **identity, "rows": rows})
            entries.append({**identity, "sha256": hashlib.sha256(data).hexdigest(),
                            "verifiedAt": "2028-01-31T03:17:00Z"})
        self.assertEqual(index, {"schemaVersion": 1, "checkedAt": "2028-01-31T03:17:00Z",
                                 "entries": entries})

    def test_pagination_limits_requests_and_keeps_thirty(self):
        site = site_for(40)
        index = self.publish(site)
        self.assertEqual([e["wrId"] for e in index["entries"]], [str(i) for i in range(40, 10, -1)])
        self.assertEqual(len(site.requests), 33)

    def test_keeps_original_text_for_dot_grouped_won(self):
        site = site_for(1)
        link = BOARD + "price2027&wr_id=1"
        site.pages[link] = site.pages[link].replace("9,000", "9.000")
        self.publish(site)
        rows = json.loads((self.prices / "1.json").read_bytes())["rows"]
        self.assertEqual([r[-1] for r in rows], ["9.000", "6,500"])

    def test_same_id_invalid_row_never_replaces_last_complete_sheet(self):
        self.publish(site_for(1))
        saved = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        for invalid in (
            CURRENT.replace("6,500", "8,000"), CURRENT.replace("6,500", "####"),
            CURRENT.replace("1,011", "2147483648"), CURRENT.replace("1,011", "1.2.3"),
            CURRENT.replace("<td>특4", '<td colspan="1000">특4'),
            CURRENT.replace("<td>6,500</td>", ""), CURRENT.split("<tr><td>특4")[0],
            CURRENT.split("<tr><td>특4")[0] + "<tr><td>특4</td>" + "<td></td>" * 5
            + "</tr></table></div>",
        ):
            site = site_for(1)
            link = BOARD + "price2027&wr_id=1"
            site.pages[link] = site.pages[link].replace(CURRENT, invalid)
            with self.subTest(invalid=invalid), self.assertRaises(DiscoveryError):
                self.publish(site)
            self.assertEqual(saved, {p: p.read_bytes() for p in self.root.rglob("*.json")})

    def test_coverage_prefers_fourteen_days_even_with_multiple_posts_per_day(self):
        dates = [NOW.date()] * 30
        dates += [dt.date(2028, 1, d) for d in (29, 28, 27, 26, 25, 24, 22, 21, 20, 19, 18, 17, 15)]
        index = self.publish(site_for(len(dates), dates=dates))
        self.assertEqual(len(index["entries"]), 30)
        self.assertEqual(len({entry["tradeDate"] for entry in index["entries"]}), 14)

    def test_excludes_sundays_and_rejects_future_dates(self):
        index = self.publish(site_for(3, dates=[dt.date(2028, 1, d) for d in (31, 30, 29)]))
        self.assertEqual([entry["wrId"] for entry in index["entries"]], ["3", "1"])
        with self.assertRaises(DiscoveryError):
            self.publish(site_for(1, end=dt.date(2028, 2, 1)))

    def test_android_limits_are_checked_before_writing(self):
        one = CURRENT[CURRENT.index("<tr><td>특4"):CURRENT.index("</table>")]
        full = one.replace("<tr>", "<tr><td>미안마</td>")
        link = BOARD + "price2027&wr_id=1"
        site = site_for(1)
        site.pages[link] = site.pages[link].replace(one, one + full * 4999)
        with self.assertRaises(DiscoveryError):
            self.publish(site)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_access_denial_stops_without_requesting_other_routes(self):
        site = site_for(1)
        site.pages[SEARCH_URL] = AccessDenied("HTTP 429")
        with self.assertRaises(AccessDenied):
            self.publish(site)
        self.assertEqual(site.requests, [SEARCH_URL])

    def test_rechecks_latest_same_id_and_reuses_older_verified_bytes_only(self):
        site = site_for(4)
        before = self.publish(site)
        latest = BOARD + "price2027&wr_id=4"
        site.pages[latest] = site.pages[latest].replace("9,000", "8,000")
        (self.prices / "1.json").write_bytes(b"damaged")
        site.requests.clear()
        after = self.publish(site)
        self.assertNotEqual(after["entries"][0]["sha256"], before["entries"][0]["sha256"])
        self.assertEqual(after["entries"][1:], before["entries"][1:])
        self.assertEqual(len(site.requests), 5)

    def test_rollover_keeps_prior_verified_days_and_scopes_reused_post_ids(self):
        self.publish(site_for(30, end=dt.date(2027, 12, 31)))
        index = self.publish(site_for(1, "price_2028"))
        self.assertEqual(len(index["entries"]), 30)
        self.assertEqual(index["entries"][0]["boTable"], "price_2028")
        self.assertEqual(index["entries"][1]["tradeDate"], "2027-12-31")
        self.assertTrue((self.prices / "1.json").exists())
        history = json.loads((self.root / "history-index.json").read_bytes())
        self.assertEqual([entry["wrId"] for entry in history["entries"]], ["1"])

    def test_empty_active_listing_cannot_erase_verified_history(self):
        self.publish(site_for(2))
        saved = self.index.read_bytes()
        site = site_for(1)
        site.pages[BOARD + "price2027"] = listing(
            "price2027", "<tr><td>게시물이 없습니다.</td></tr>", "0")
        with self.assertRaises(DiscoveryError):
            self.publish(site)
        self.assertEqual(self.index.read_bytes(), saved)

    def test_empty_new_board_retains_verified_history(self):
        prior = self.publish(site_for(2))
        site = site_for(1, "price_2028")
        site.pages[BOARD + "price_2028"] = listing(
            "price_2028", "<tr><td>게시물이 없습니다.</td></tr>", "0")
        index = self.publish(site)
        self.assertEqual(json.loads(self.board.read_bytes())["listingUrl"], BOARD + "price_2028")
        self.assertEqual(index["entries"], prior["entries"])

    def test_age_out_keeps_verified_timestamp_and_does_not_delete_unrelated_files(self):
        days = [dt.date(2027, 12, 31) - dt.timedelta(days=i) for i in range(40)]
        days = [day for day in days if day.weekday() != 6]
        initial = NOW - dt.timedelta(days=4)
        site = site_for(30, dates=days[:30])
        update_board(self.board, fetch=site, now=lambda: initial)
        first = json.loads(self.index.read_bytes())["entries"][-1]
        unrelated = self.prices / "888.json"
        unrelated.write_bytes(b"untouched")
        # First run after upgrading a checkout without verification metadata.
        (self.root / ".github" / "price-checks.json").unlink(missing_ok=True)
        update_board(self.board, fetch=site, now=lambda: NOW - dt.timedelta(days=2))
        self.publish(site_for(31, dates=[dt.date(2028, 1, 1)] + days[:30]))
        history = json.loads((self.root / "history-index.json").read_bytes())
        self.assertEqual(history["entries"], [{**first, "verifiedAt": "2028-01-27T03:17:00Z"}])
        self.assertEqual(history["checkedAt"], "2028-01-31T03:17:00Z")
        self.assertEqual(unrelated.read_bytes(), b"untouched")
        self.assertEqual(hashlib.sha256((self.prices / "1.json").read_bytes()).hexdigest(), first["sha256"])
        # Restored rows move back out of history without removing the latest trade.
        self.publish(site_for(30, dates=[dt.date(2028, 1, 3)] + days[:29]))
        older = json.loads((self.root / "history-index.json").read_bytes())["entries"]
        self.assertNotIn("1", [row["wrId"] for row in older])

    def test_each_day_rechecks_one_rotating_older_sheet_and_latest(self):
        site = site_for(5)
        before = self.publish(site)["entries"]
        for id_ in range(1, 5):
            url = BOARD + f"price2027&wr_id={id_}"
            site.pages[url] = site.pages[url].replace("9,000", "8,000").replace("2,500", "2,600")
        for day in range(4):
            site.requests.clear()
            update_board(self.board, fetch=site, now=lambda: NOW + dt.timedelta(days=day))
            after = json.loads(self.index.read_bytes())["entries"]
            self.assertEqual(len(site.requests), 4)
            self.assertEqual(before[0]["sha256"], after[0]["sha256"])
            self.assertEqual(sum(a["sha256"] != b["sha256"] for a, b in zip(before, after)), day + 1)
            if day == 1:
                self.assertEqual(2, sum(e["verifiedAt"] == "2028-02-01T03:17:00Z" for e in after))

    def test_preview_verifies_full_feed_without_writing(self):
        site = site_for(3)
        update_board(fetch=site, now=lambda: NOW, preview_root=self.root)
        self.assertIn(BOARD + "price2027&wr_id=1", site.requests)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_anonymous_smoke_retries_stale_latest_price(self):
        self.publish(site_for(2))
        base = PUBLIC_URL.rsplit("/", 1)[0]
        seen = []
        def fetch(url):
            seen.append(url)
            if url.endswith("/2.json") and seen.count(url) == 1:
                return b"old"
            return (self.root / url.removeprefix(base + "/")).read_bytes()
        verify_published(self.board, fetch=fetch, pause=lambda _: None)
        self.assertIn(PUBLIC_URL, seen)
        self.assertIn(base + "/market-index.json", seen)
        self.assertIn(base + "/history-index.json", seen)
        self.assertEqual(seen.count(base + "/prices/price2027/2.json"), 2)

    def test_bad_older_detail_aborts_without_touching_last_good_snapshot(self):
        self.publish(site_for(1))
        def files():
            return {p: p.read_bytes() for p in self.root.rglob("*.json")}
        previous = files()
        for invalid in (DiscoveryError("HTTP 403"), LEGACY.replace("평균가", "비고"),
                        LEGACY.replace("4,000", "1").replace("3,000", "2")):
            site = site_for(2)
            key = BOARD + "price2027&wr_id=1"
            site.pages[key] = invalid if isinstance(invalid, DiscoveryError) else site.pages[key].replace(LEGACY, invalid)
            with self.subTest(error=invalid), self.assertRaises(DiscoveryError):
                self.publish(site)
            self.assertEqual(files(), previous)


if __name__ == "__main__":
    unittest.main()
