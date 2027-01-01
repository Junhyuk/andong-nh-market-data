# Official calendar and publication checks

This Worker reads the official 시세동향 menu and price board. Its public [auction dates](https://andong-nh-market-sync.junhyuk7-lee.workers.dev/v1/auction-dates) contain only board identifiers, post identifiers, titles, and Korean trading dates. The Worker parses the first page. The GitHub runner can also import official HTML listing pages into the same calendar. The date API never constructs dates from the GitHub price indexes. The existing version 1 price files remain usable on Android 86.

## GitHub deployment for the existing Worker

[Deploy NH Worker](https://github.com/Junhyuk/andong-nh-market-data/actions/workflows/deploy-worker.yml) updates only `andong-nh-market-sync`. The existing Worker must already have the two module files and the bindings described below.

1. Copy your Cloudflare Account ID. Create a [Cloudflare API token](https://developers.cloudflare.com/workers/authorization/) scoped to this one Worker with Editor permission. Do not copy the Global API Key or grant D1 access.
2. Add two [GitHub Actions repository secrets](https://github.com/Junhyuk/andong-nh-market-data/settings/secrets/actions) named `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`. Leave the ingest and dispatch credentials in place.
3. Run **Deploy NH Worker** on `main`. Leave **Check Cloudflare settings without deploying** unchecked for the first release. Checking it tests read access and the live configuration only. Saving secrets alone does not trigger a run.
4. Check the **deploy** job summary for the live version at 100%. No market requests, D1 migrations, timer resets or GitHub dispatch tests are part of this release.

After setup, pushes to `main` changing `auction-closures.json`, `cloudflare/worker.mjs`, `cloudflare/timer.mjs` or `cloudflare/deploy-modules.mjs` deploy after the tests pass. Changes only to deployment tooling, tests or npm manifests run tests only. Market data updates do not trigger this workflow. Run the offline deployment tests with `node --test deploy.test.mjs` in this directory on Node 24.

Treat main as the source of truth for both modules. Reconcile any dashboard-only edits in GitHub before a release. The [version patch](https://developers.cloudflare.com/api/workers/versions/latest/methods/edit/) inherits existing settings. The deploy job checks the candidate modules and bindings before switching traffic. It stops on split traffic, a pending version or unexpected bindings. In that case, inspect **Workers & Pages → andong-nh-market-sync → Deployments** before continuing. For rollback, choose the previous production version in that dashboard and reconcile main before the next deployment. Avoid simultaneous manual dashboard edits.

## Operations

1. Run `npm ci` and `npm test` here. The tests use an isolated Workers runtime with D1 and simulated external requests. Run `python3 -B -m unittest discover -s tests` from the repository root.
2. Apply `schema.sql` to the dedicated D1 database and bind it as `DB` on the module Worker `andong-nh-market-sync`. Use the compatibility date `2026-08-06`. Use Deploy NH Worker to inline validated closure dates into `worker.mjs` and deploy it with `timer.mjs` as the entry module. The raw GitHub source imports a local JSON file. Bind `TIMER` to `MarketTimer`, applying a v1 SQLite Durable Object migration for the new class only on first deployment. Retain both secrets.
3. Configure the same random `ANDONG_DATE_INGEST_TOKEN` as a repository Actions secret and a Worker secret. Use a separate Worker secret `ACTIONS_DISPATCH_TOKEN` restricted to Actions read/write on Junhyuk/andong-nh-market-data only. Keep all values out of source control and logs. Renew the dispatch credential before expiry.
4. Run the manual `dates_only` workflow once for backfill or after a historical repair. It parses the official pages from 2025 onward, checks counts and uniqueness, sends batches of at most 100 entries with redirects disabled and verifies the public API. It has read-only repository access.
5. Authenticated operator checks take a Bearer ingest credential. POST `/v1/check-source` reads the current official page. POST `/v1/dispatch-preview` starts a read-only GitHub preview to smoke-test the integration. POST `/v1/check-now` runs the ordinary guarded check outside the schedule. Import uses POST `/v1/official-listings`.
6. POST `/v1/timer-start` with the same operator credentials to arm the dedicated Durable Object alarm. This is idempotent. Check `/v1/timer-status` by authenticated POST for the last outcome and next Unix timestamp in milliseconds. No account cron slot is required. The GitHub workflow accepts dispatches only. Its independent daily trigger has been retired.

The timer checks every five minutes from 09:30 to 17:50 KST and again at 18:30 and 20:30 on open days. Scheduled and manual source requests are blocked before 09:30 KST. Sundays and [January 1–3, 2027](https://adnacf.co.kr/web/data/editor/2612/2e3049d4c84d78e49ac5ca350150df5e_1798073713_2612.png) are closed all day. Even a previously scheduled alarm or check-now returns closed before any source, D1 or GitHub work. The next eligible alarm after the New Year closure is January 4 at 09:30 KST. Read-only endpoints continue serving the last verified snapshot without advancing its timestamps. Android’s 48-hour limit can therefore expire. Edit only [auction-closures.json](../auction-closures.json) for new confirmed closures. The collector reads it locally and the release job embeds its dates in the Worker. Authenticated source checks, dispatch previews, check-now and mirror sync also skip outbound requests on closed days. A stale page is checked independently at 15 minutes past the hour. An unavailable origin can be checked from the runner. A unique D1 claim limits automatic dispatch to one per five-minute slot. If the site changes, the next run rediscovers its menu. A malformed price file, transient dispatch failure or unverifiable date leaves the next slot eligible.

The Worker verifies the publicly readable index, matched board/post/day, SHA-256, nonempty rows and prices against the independently parsed calendar. A successful Korean day is recorded in `completed`. Later scheduled ticks return before fetching the site or requesting another workflow. Manual preview, archive repair and explicit publication remain available on open days. The next KST day gets a new key. Check the Worker logs for source, dispatch and public-verification failures and the workflow log for anonymous readback.

## Android price delivery

The publisher verifies the public GitHub bytes first. After a new or corrected publication, it requests a mirror sync with only the two file digests and the latest official date, board and post. The Worker checks those identities against D1 and refetches both files from the fixed public repository. Its scheduled check can also populate the mirror. The verified pair and completion marker are committed together. A stale or invalid response preserves the last known good pair.

* GET `/v1/market-index.json` serves the exact v1 GitHub index, including acquisition times.
* GET `/v1/latest-price.json?sha256=<digest>` returns only the matching latest price file. A mismatched hash returns HTTP 404. Earlier dates continue to use the GitHub archive.
* POST `/v1/sync-market` is restricted to the authenticated publisher. The app only reads public routes. It holds no credentials and cannot trigger an Actions run.

Apply the additive schema changes before deployment and retain both Worker secrets. The `auction_date_order` index matches the archive sort, avoiding an extra full scan.
