"""One-time offline import of verified 2025+ market audit files. Never fetches the network."""

import argparse
import csv
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from price_rows import WEIGHT, extract_rows, select_table
from update_board import (
    HISTORY, INDEX, KST, DiscoveryError, PageParser, atomic_write, board_link,
    encode_detail, history_bytes, price_path, timestamp, trade_date, verify_detail,
)

# Exact post, date and source layout for independently reviewed legacy mislabels.
SIZE_THEN_WEIGHT = {"312": "2025-12-17", "261": "2025-10-20", "258": "2025-10-16"}
WEIGHT_THEN_SIZE = {
    "308": "2025-12-12", "282": "2025-11-13", "278": "2025-11-08",
    "244": "2025-09-24", "213": "2025-08-20", "176": "2025-07-08",
}


def archived_rows(article, table, post, day):
    selected = select_table(article)
    if not selected:
        raise DiscoveryError(f"No price table for {table}/{post}")
    fields, rows = selected
    if table != "price2025":
        return extract_rows(fields, rows)
    # Only the grade, size and weight labels can be wrong. Preserve all
    # source strings and leave all quantity and price columns untouched.
    if SIZE_THEN_WEIGHT.get(post) == day:
        expected, actual = (2, 3, 4), (2, 4, 3)
    elif WEIGHT_THEN_SIZE.get(post) == day:
        expected, actual = (2, 4, 3), (2, 3, 4)
    elif (post, day) == ("219", "2025-08-27"):
        expected, actual = (2, 4, 3), (3, 4, 2)
    elif (post, day) == ("175", "2025-07-07"):
        expected = actual = (2, 4, 3)
        for row in rows:
            if (len(row) == 9 and row[:3] == ["옥수수", "미백", "1"]
                    and row[3] in {"1등", "2등", "3등"} and row[4] in {"30개", "31개", "없음"}):
                row[2], row[3] = row[3], row[2]
    else:
        return extract_rows(fields, rows)
    names = ("등급", "크기", "중량")
    if tuple(fields.get(key) for key in names) != expected:
        raise DiscoveryError(f"Unexpected reviewed layout in {table}/{post}")
    fields.update(zip(names, actual))
    for row in rows:
        if not any(v.strip("\ufeff ") for v in row):
            continue
        numeric = [i for i in (2, 3, 4) if i < len(row) and WEIGHT.fullmatch(row[i])]
        if len(row) != 9 or numeric != [actual[2]]:
            raise DiscoveryError(f"Ambiguous reviewed weight in {table}/{post}")
    return extract_rows(fields, rows)


def read_archive(directory, acquired, record):
    table, post = record["bo_table"], record["wr_id"]
    date = dt.date.fromisoformat(record["trade_date"])
    name = f"live/{table}-{post}.html"
    url = record["requested_url"]
    if (record["file"] != name or record["http_status"] != "200" or record["final_url"] != url
            or board_link(url, url, detail=True) != (table, post) or date > acquired or date.weekday() == 6):
        raise DiscoveryError(f"Invalid archived source for {table}/{post}")
    path = directory / name
    data = path.read_bytes()
    if len(data) != int(record["bytes"]):
        raise DiscoveryError(f"Archive size mismatch for {table}/{post}")
    page = PageParser(data.decode("utf-8")).root
    title = record["title"]
    subject_day = trade_date(title)
    verify_detail(page, url, table, post, title, subject_day)
    article = next(page.elements("article", css_class="board-view"))
    weekday = re.search(r"\(\s*([월화수목금토일])\s*\)", title)
    if weekday and weekday[1] != "월화수목금토일"[date.weekday()]:
        raise DiscoveryError(f"Weekday mismatch for {table}/{post}")
    if date != subject_day:
        # Like the Android archive resolver, require independent evidence
        # in the price sheet and agreement with the subject's weekday.
        dated = any(re.search(r"2025년\s*12월\s*26(?![0-9])", cell.text())
                    for content in article.elements(css_class="view-content")
                    for cell in content.elements("td"))
        if not (table == "price2025" and post == "321" and date.isoformat() == "2025-12-26"
                and subject_day == dt.date(2025, 12, 25) and weekday and dated):
            raise DiscoveryError(f"Unsupported date mismatch for {table}/{post}")
    identity = {"boTable": table, "wrId": post, "tradeDate": date.isoformat()}
    rows = archived_rows(article, table, post, date.isoformat())
    if not rows:
        raise DiscoveryError(f"No verified rows in {table}/{post}")
    payload = encode_detail(identity, rows)
    recorded = dt.datetime.fromtimestamp(path.stat().st_mtime, KST)
    start = dt.datetime.combine(acquired, dt.time.min, KST)
    end = dt.datetime.combine(acquired, dt.time.max, KST)
    verified = timestamp(min(end, max(start, recorded)))
    return {**identity, "sha256": hashlib.sha256(payload).hexdigest(), "verifiedAt": verified}, payload


def seed(root, sources):
    recent = json.loads((root / INDEX).read_bytes())["entries"]
    current = {(e["boTable"], e["wrId"]) for e in recent}
    candidates = {}
    for directory, acquired in sorted(sources, key=lambda pair: pair[1]):
        with (directory / "manifest.tsv").open(encoding="utf-8", newline="") as manifest:
            for record in csv.DictReader(manifest, dialect="excel-tab"):
                key = record["bo_table"], record["wr_id"]
                if record["trade_date"] >= "2025-01-01" and key not in current:
                    price_path(*key)
                    if key in candidates and candidates[key][2]["trade_date"] != record["trade_date"]:
                        raise DiscoveryError(f"Conflicting archive dates for {key}")
                    candidates[key] = directory, acquired, record
    history = {}
    if (root / HISTORY).exists():
        for entry in json.loads((root / HISTORY).read_bytes())["entries"]:
            key = entry["boTable"], entry["wrId"]
            if key not in current:
                history[key] = entry
    output = {}
    for key, args in candidates.items():
        entry, payload = read_archive(*args)
        if key not in history or history[key]["verifiedAt"] <= entry["verifiedAt"]:
            history[key] = entry
            output[root / price_path(*key)] = payload
    for path, payload in output.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, payload)
    atomic_write(root / HISTORY, history_bytes(history.values(), timestamp(dt.datetime.now(dt.timezone.utc))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", nargs=2, action="append", required=True, metavar=("DATE_KST", "DIRECTORY"))
    args = parser.parse_args()
    seed(Path.cwd(), [(Path(path), dt.date.fromisoformat(day)) for day, path in args.audit])
