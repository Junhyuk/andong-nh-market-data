import datetime as dt
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from test_update_board import BOARD, detail
from test_market import LEGACY
from update_board import DiscoveryError
from seed_history import seed


class OfflineSeedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.audit = self.output / "input"
        (self.audit / "live").mkdir(parents=True)
        (self.output / "market-index.json").write_text('{"schemaVersion":1,"entries":[]}')
        self.acquired = dt.date(2026, 9, 13)

    def archive(self, post, content, day, title=None):
        href = BOARD + f"price2025&wr_id={post}"
        title = title or day.strftime("%Y년 %m월 %d일 공판장 시세표")
        raw = detail(href, title, content=content).encode()
        path = self.audit / "live" / f"price2025-{post}.html"
        path.write_bytes(raw)
        os.utime(path, (1893456000, 1893456000))
        (self.audit / "manifest.tsv").write_text(
            "bo_table\twr_id\tfile\ttitle\ttrade_date\trequested_url\tfinal_url\thttp_status\tbytes\n"
            f"price2025\t{post}\tlive/{path.name}\t{title}\t{day}\t{href}\t{href}\t200\t{len(raw)}\n")
        return path

    def seed(self):
        seed(self.output, [(self.audit, self.acquired)])

    def sheet(self, post):
        return json.loads((self.output / "prices" / "price2025" / f"{post}.json").read_bytes())

    def test_date_exception_requires_sheet_and_weekday_and_clamps_mtime(self):
        title = "2025년 12월 25일(금) 공판장 시세표"
        day = dt.date(2025, 12, 26)
        stamp = "<tr><td>2025년 12월 26 안동농협공판장 시세표</td></tr>"
        for invalid in (LEGACY, LEGACY.replace("<table>", "<table>" + stamp.replace("26", "23"))):
            self.archive(321, invalid, day, title)
            with self.assertRaises(DiscoveryError):
                self.seed()
        self.archive(321, LEGACY.replace("<table>", "<table>" + stamp), day, title)
        self.seed()
        history = json.loads((self.output / "history-index.json").read_bytes())
        entry = history["entries"][0]
        self.assertEqual(entry["tradeDate"], "2025-12-26")
        self.assertEqual(entry["verifiedAt"], "2026-09-13T14:59:59Z")
        self.assertEqual(self.sheet(321)["tradeDate"], "2025-12-26")
        self.assertEqual(hashlib.sha256((self.output / "prices/price2025/321.json").read_bytes()).hexdigest(),
                         entry["sha256"])

    def test_explicit_swaps_only_for_reviewed_sheets(self):
        for post, day, indexes in (
            (312, "2025-12-17", (2, 4, 3)), (261, "2025-10-20", (2, 4, 3)),
            (258, "2025-10-16", (2, 4, 3)), (308, "2025-12-12", (2, 3, 4)),
            (282, "2025-11-13", (2, 3, 4)), (278, "2025-11-08", (2, 3, 4)),
            (244, "2025-09-24", (2, 3, 4)), (213, "2025-08-20", (2, 3, 4)),
            (176, "2025-07-08", (2, 3, 4)), (219, "2025-08-27", (3, 4, 2)),
            (175, "2025-07-07", (3, 4, 2)),
        ):
            with self.subTest(post=post):
                header = ["품목명", "품종명", "등급", "중량", "크기", "수량", "최고가", "최저가", "평균가"]
                if post in (312, 261, 258):
                    header[3:5] = ["크기", "중량"]
                cells = ["옥수수", "미백", "", "", "", "7", "150", "50", "110"]
                for index, value in zip(indexes, ("1등", "30개", "1")):
                    cells[index] = value
                body = ('<div class="view-content"><table><tr><th>' + "</th><th>".join(header)
                        + "</th></tr><tr><td>" + "</td><td>".join(cells) + "</td></tr></table></div>")
                self.archive(post, body, dt.date.fromisoformat(day))
                self.seed()
                self.assertEqual(self.sheet(post)["rows"], [["옥수수", "미백", "1등", "30개", "1",
                                                            "7", "150", "50", "110"]])
                self.archive(999, body, dt.date.fromisoformat(day))
                with self.assertRaises(DiscoveryError):
                    self.seed()

    def test_ambiguous_numeric_dimensions_never_trigger_a_reviewed_exception(self):
        body = LEGACY.replace("대", "1").replace("중</td>", "2</td>")
        self.archive(312, body, dt.date(2025, 12, 17))
        with self.assertRaises(DiscoveryError):
            self.seed()

    def test_does_not_republish_unverified_archives(self):
        path = self.archive(501, LEGACY, dt.date(2025, 2, 1))
        path.write_bytes(path.read_bytes().replace(b"wr_id=501", b"wr_id=502"))
        with self.assertRaises(DiscoveryError):
            self.seed()
        self.assertFalse((self.output / "history-index.json").exists())
