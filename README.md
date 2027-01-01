# Andong Nonghyup market prices

Source · [안동농협 농산물공판장 시세동향](https://adnacf.co.kr/web/). This public feed contains only the identifiers, trading dates and price table fields needed for a read-only fallback. The official market publishes the figures. For corrections, consult its original listing linked in the pointer.

| File | Schema version 1 |
| --- | --- |
| [board.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/board.json) | `schemaVersion`, canonical HTTPS `listingUrl` and UTC `checkedAt` with a trailing Z |
| [market-index.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/market-index.json) | `schemaVersion`, the same `checkedAt` and newest-first `entries`. Each entry has `boTable`, `wrId`, ISO `tradeDate`, UTC `verifiedAt` for that sheet and lowercase `sha256` of the exact UTF-8 file bytes. |
| [history-index.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/history-index.json) | Same structure for earlier posts. The top-level `checkedAt` records generation time. Each entry keeps its individual acquisition time. |
| `prices/{boTable}/{wrId}.json` | `schemaVersion`, `boTable`, `wrId`, `tradeDate` and `rows`. Each row contains nine strings in order of product, variety, grade, size, weight, quantity, high, low and average. Merged cells are expanded. Missing product or size fields are empty strings. |

The updater finds the official 시세동향 menu link through a title search for 공판장 시세표 or the homepage. It validates board, post, title, date and numeric price rows before publishing. It keeps up to 30 posts, reserving space for 14 distinct trading days when available. Sundays are excluded. The updater carries verified history across board changes, rechecks the latest trading day and one rotating older post each day, and reuses older files only when identity, date, hash and rows still validate. A damaged data row in an existing sheet stops the update before it can replace the verified version. The workflow makes serial requests, stops on access denial or rate limiting, and publishes a single commit only after successful validation. Clients should keep their last verified data if the index and price hashes disagree during GitHub cache propagation.

Automated probes check the validated board URL directly even when the 24-hour refresh is due. A due refresh must still verify the price sheets. For board changes, discovery checks the official homepage menu first. A refusal stops source requests. Every Sunday and the [announced New Year closure](https://adnacf.co.kr/web/data/editor/2612/2e3049d4c84d78e49ac5ca350150df5e_1798073713_2612.png) on January 1–3, 2027 are closed in Korea. The CLI skips discovery, import and verification on these dates, including evening runs. Cached prices and timestamps stay unchanged, so the Android 48-hour fallback may expire.

The [Cloudflare market timer](cloudflare/README.md) checks the official board at five-minute intervals from 09:30 through 17:50 KST on auction days, with late freshness checks at 18:30 and 20:30. It dispatches this workflow when needed and stops on a verified trading day. No separate GitHub cron runs after publication. Manual runs before 09:30 KST also skip external collection. For a read-only preview, open **Actions** → **Market board pointer** → **Run workflow** and leave **Publish the verified pointer and price files to main** unchecked. To publish manually, select `main` and check the option. The publish job checks anonymous raw access to the pointer, both indexes and latest price file with up to five minutes of retry delays.

Run the fixture suite and live read-only preview locally with Python 3.

```sh
python3 -m unittest discover -s tests -v
python3 update_board.py discover
```


## Historical data

When a verified post from 2025 onward leaves the recent window, the updater keeps its price file and moves its entry into history. The publisher tracks verification times for the recent window by file hash in `.github/price-checks.json`. Daily runs read the historical index locally without downloading historical sheets again. Clients can use the recent index independently.

The initial archive uses saved public market sheets acquired on September 13 and November 28, 2026 (KST). Each acquisition timestamp uses the file modification time bounded by its known acquisition date. The importer checks the original URL, board, post ID, title, trading date, response size and numeric rows. Overlapping entries use the later recording. Existing current entries take precedence.

The initial import retained 150,633 verified rows across 564 historical dates. It excluded five non-data rows, 19 unreadable minimum prices, 11 invalid weights and seven averages outside their reported ranges. Every audited date from 2025 onward had usable data.

### Reviewed source exceptions on `price2025`

The following exceptions apply only to the named offline records. Columns use one-based positions, and all prices and quantities retain their original text.

| Post IDs | Verified interpretation |
| --- | --- |
| 312, 261, 258 | The headings say grade, size, weight. Body columns 3–5 hold grade, weight, size. |
| 308, 282, 278, 244, 213, 176 | The headings say grade, weight, size. Body columns 3–5 hold grade, size, weight. |
| 219 | The headings say grade, weight, size. Body columns 3–5 hold weight, grade, size. |
| 175 | Seven 미백 corn rows put weight 1 in column 3 and grade 1등, 2등 or 3등 in column 4. Other rows keep the published layout. |
| [321](https://adnacf.co.kr/web/bbs/board.php?bo_table=price2025&wr_id=321) | The headline says December 25 and Friday. The listing, sheet date, posting timestamp and weekday agree on Friday, December 26, 2025. |

To rebuild from locally held audits, supply each acquisition date in KST and its directory containing `manifest.tsv` and `live/`. The importer publishes no source pages.

```sh
python3 seed_history.py --audit 2026-09-13 "$SEPTEMBER_AUDIT" --audit 2026-11-28 "$NOVEMBER_AUDIT"
```

## 경매 휴장 공지 반영

[auction-closures.json](auction-closures.json)에 이 시장의 공식 팝업 또는 공지사항에서 확인한 전일 경매 휴장일만 추가합니다. 한국 시간 기준 매주 일요일은 항상 휴장입니다. 별도의 웹 조회 없이 파일에서 날짜를 읽습니다.

- 공지별로 `dates`에 연도를 포함한 실제 휴장일을 각각 YYYY-MM-DD로 기록하고 `source`에 공식 공지 또는 이미지의 HTTPS 주소를 남깁니다. 한 날짜는 한 번만 기록합니다.
- 경매 재개일, 하역·선별 휴무, 일부 품목 휴무, 단순 게시 지연은 제외합니다. 공지가 사라져도 등록한 날짜는 유지합니다. 명시적 정정 공지가 있으면 해당 날짜만 수정하고 정정 근거를 커밋에 남깁니다.
- 공지 확인은 별도 예약 작업이 담당합니다. 이미지 날짜가 불명확하거나 공지끼리 충돌하면 기존 일정을 유지하고 검토합니다. 일요일과 등록된 휴장일에는 해당 시장 웹사이트를 조회하지 않습니다.
- 달력 변경 시 Deploy NH Worker가 검증 후 날짜를 Worker 코드에 포함해 배포합니다. 배포 작업의 성공 및 운영 버전 확인 로그를 확인합니다.
