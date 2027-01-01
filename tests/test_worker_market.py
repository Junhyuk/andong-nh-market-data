import datetime as dt
import hashlib
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from update_board import AccessDenied, DiscoveryError, WORKER_URL, verify_worker_market


class Response(io.BytesIO):
    status = 200

    def geturl(self):
        return WORKER_URL + "sync-market"


@patch.dict("os.environ", {"ANDONG_DATE_INGEST_TOKEN": "fixture-credential"})
@patch("update_board.build_opener")
class WorkerMarketTests(unittest.TestCase):
    def setUp(self):
        self.price = b'{"schemaVersion":1}\n'
        self.entry = {"tradeDate": "2026-12-24", "wrId": "628", "boTable": "price2025",
                      "sha256": hashlib.sha256(self.price).hexdigest()}
        self.index = json.dumps({"entries": [{**self.entry, "verifiedAt": "example"}]}, indent=2).encode()
        self.files = {WORKER_URL + "market-index.json": self.index,
                      WORKER_URL + "latest-price.json?sha256=" + self.entry["sha256"]: self.price}

    def test_byte_match_skips_auth_and_writes(self, opener):
        verify_worker_market(self.index, self.price, get=self.files.__getitem__)
        opener.assert_not_called()

    def test_stale_price_syncs_once_then_rechecks_both_without_reposting(self, opener):
        opener.return_value.open.return_value = Response(b'{"ok":true}')
        seen = []
        pauses = []

        def get(url):
            seen.append(url)
            if "latest-price" in url and seen.count(url) < 3:
                return self.price.rstrip()
            return self.files[url]

        verify_worker_market(self.index, self.price, get=get, pause=pauses.append)
        self.assertEqual(seen, list(self.files) * 3)
        self.assertEqual(len(pauses), 1)
        opener.return_value.open.assert_called_once()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, WORKER_URL + "sync-market")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("User-agent"), "AndongMarketBoardPointer/1.0")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-credential")
        self.assertEqual(json.loads(request.data), {
            **self.entry, "indexSha256": hashlib.sha256(self.index).hexdigest()})

    def test_rollout_404_is_retried_only_for_sync_and_does_not_repeat_success(self, opener):
        opener.return_value.open.side_effect = [
            HTTPError(WORKER_URL, 404, "old Worker route", {}, None),
            Response(b'{"ok":true}'),
        ]
        pauses = []
        verify_worker_market(self.index, self.price,
                             get=lambda url: self.files[url] if opener.return_value.open.call_count == 2 else b"",
                             pause=pauses.append)
        self.assertEqual(opener.return_value.open.call_count, 2)
        self.assertEqual(pauses, [3])

    def test_missing_index_and_transient_origin_lag(self, opener):
        opener.return_value.open.side_effect = [
            HTTPError(WORKER_URL, 409, "stale", {}, None),
            HTTPError(WORKER_URL, 503, "unavailable", {}, None),
            Response(b'{"ok":true}'),
        ]

        def get(url):
            if opener.return_value.open.call_count < 3:
                raise DiscoveryError("HTTP 503")
            return self.files[url]

        verify_worker_market(self.index, self.price, get=get, pause=lambda _: None)
        self.assertEqual(opener.return_value.open.call_count, 3)

    def test_access_denial_stops_and_stale_index_after_ack_fails_boundedly(self, opener):
        def denied(url):
            raise AccessDenied("HTTP 403")
        with self.assertRaises(AccessDenied):
            verify_worker_market(self.index, self.price, get=denied)
        opener.assert_not_called()
        pauses = []
        opener.return_value.open.return_value = Response(b'{"ok":true}')
        with self.assertRaises(DiscoveryError):
            verify_worker_market(self.index, self.price, get=lambda _: b"old", pause=pauses.append)
        self.assertEqual(len(pauses), 2)
        opener.return_value.open.assert_called_once()


class WorkerMarketCliTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("update_board.CLOSED_SESSIONS", {dt.date(2027, 1, d) for d in (1, 2, 3)}))

    @patch("update_board.verify_worker_market")
    @patch("update_board.verify_calendar")
    @patch("update_board.verify_published")
    def test_only_full_published_calendar_check_can_sync_market(self, published, calendar, sync):
        from update_board import main
        open_day = dt.datetime(2027, 1, 4, 3, tzinfo=dt.timezone.utc)

        verified = (b'{"entries":[{"wrId":"628"}]}', b"checked price data")
        published.return_value = verified
        with patch("sys.argv", ["update_board.py", "verify", "--file", "board.json"]):
            self.assertEqual(main(now=open_day), 0)
        with patch("sys.argv", ["update_board.py", "dates-only"]), \
                patch("update_board.archive_dates", return_value=[]), patch("update_board.send_dates"):
            self.assertEqual(main(now=open_day), 0)
        with patch("sys.argv", ["update_board.py", "discover"]), \
                patch("update_board.update_board", return_value=b""), patch("sys.stdout"):
            self.assertEqual(main(now=open_day), 0)
        sync.assert_not_called()
        with patch("sys.argv", ["update_board.py", "verify", "--file", "board.json", "--check-dates"]):
            calendar.side_effect = DiscoveryError("calendar unavailable")
            with self.assertLogs(level="ERROR"):
                self.assertEqual(main(now=open_day), 1)
            sync.assert_not_called()
            calendar.side_effect = None
            self.assertEqual(main(now=open_day), 0)
            sync.assert_called_once_with(*verified)
