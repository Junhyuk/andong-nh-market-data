# Andong Nonghyup market prices

Source · [안동농협 농산물공판장 시세동향](https://adnacf.co.kr/web/). This public feed contains only the identifiers, trading dates and price table fields needed for a read-only fallback. The official market publishes the figures. For corrections, consult its original listing linked in the pointer.

| File | Schema version 1 |
| --- | --- |
| [board.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/board.json) | `schemaVersion`, canonical HTTPS `listingUrl` and UTC `checkedAt` with a trailing Z |
| [market-index.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/market-index.json) | `schemaVersion`, the same `checkedAt` and newest-first `entries`. Each entry has `boTable`, `wrId`, ISO `tradeDate` and lowercase `sha256` of the exact UTF-8 file bytes. |
| `prices/{boTable}/{wrId}.json` | `schemaVersion`, `boTable`, `wrId`, `tradeDate` and `rows`. Each row contains nine strings in order of product, variety, grade, size, weight, quantity, high, low and average. Merged cells are expanded. Missing product or size fields are empty strings. |

The updater finds the official 시세동향 menu link through a title search for 공판장 시세표 or the homepage. It validates board, post, title, date and numeric price rows before publishing. It keeps up to 30 posts, reserving space for 14 distinct trading days when available. Sundays are excluded. The updater carries verified history across board changes, rechecks the latest trading day and reuses older files only when identity, date, hash and rows still validate. A damaged data row in an existing sheet stops the update before it can replace the verified version. The workflow makes serial requests, stops on access denial or rate limiting, and publishes a single commit only after successful validation. Clients should keep their last verified data if the index and price hashes disagree during GitHub cache propagation.

The workflow runs daily at 12:17 KST (03:17 UTC). For a read-only preview, open **Actions** → **Market board pointer** → **Run workflow** and leave **Publish the verified pointer and price files to main** unchecked. To publish manually, select `main` and check the option. The publish job checks anonymous raw access to the pointer, index and latest price file with up to five minutes of retry delays.

Run the fixture suite and live read-only preview locally with Python 3.

```sh
python3 -m unittest discover -s tests -v
python3 update_board.py discover
```
