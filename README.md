# Andong Nonghyup market board pointer

[board.json](https://raw.githubusercontent.com/Junhyuk/andong-nh-market-data/main/board.json) is a public JSON pointer to the current 안동농협 농산물공판장 시세동향 listing. It contains three fields.

| Field | Meaning |
| --- | --- |
| `schemaVersion` | Integer `1` |
| `listingUrl` | Canonical HTTPS first-page listing on `adnacf.co.kr/web/bbs/board.php` with a single `bo_table` parameter |
| `checkedAt` | Time of the last successful verification in UTC, to the second, with a trailing `Z` |

The updater searches the official site's post titles for `공판장 시세표` using `/web/bbs/search.php` with `sfl=wr_subject` and `stx=공판장 시세표`. It follows the search page's current `시세동향` menu link and verifies the first listing page and checks that its first row has a matching dated detail with at least one numeric price row. A verified empty listing can also be published. If the search route fails, the updater tries the official homepage menu. Discovery failure leaves the last published pointer available with its previous `checkedAt`.

The workflow runs daily at 12:17 KST (03:17 UTC). For a read-only preview, open **Actions** → **Market board pointer** → **Run workflow** and leave **Publish the verified pointer to main** unchecked. To publish manually, select `main` and check the option. The publish job verifies the exact anonymous raw URL and allows up to five minutes of retry delays for GitHub cache propagation. Clients can keep their last verified pointer if the raw URL is temporarily unavailable.

Run the fixture suite and the live read-only preview locally with Python 3.

```sh
python3 -m unittest discover -s tests -v
python3 update_board.py discover
```
