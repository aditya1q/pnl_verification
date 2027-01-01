# Audit report — P&L verification app

Date: 2027-01-01. Scope: backend (FastAPI + pymongo), MongoDB, upload pipeline, P&L engine, React frontend.

The backend is Python, not Node: "event loop" below means uvicorn's asyncio loop, and "bulk operations" means
pymongo `bulk_write` / `insert_many`. There are no background jobs or scheduled tasks in the project.

Status values: **Pending** (found, not fixed), **Fixed** (changed), **Verified** (changed and tested),
**Not changed** (left as is, with the reason).

## 1. Baseline measurements (before any change)

Measured on this machine against the live databases (read only) and a clone of the Motilal database
(`pnl_bench`) for the write test. Median of 3 runs.

| What | Motilal | HKKR |
|---|---|---|
| NSE+BSE summary / daily / monthly / positions | 838 / 1,175 / 1,228 / 602 ms | 461 / 590 / 615 / 348 ms |
| MCX summary / daily / monthly / positions | 1,873 / 2,269 / 2,348 / 1,529 ms | 1,142 / 1,147 / 1,152 / 865 ms |
| Compare: mismatch check NSE / BSE / MCX | 1,344 / 968 / 3,479 ms | (both brokers) |
| Per-request overhead (new DB connection + ping) | 29 ms | |
| MCX rebuild that runs after every MCX import | 29,726 ms | |

Database sizes that matter: `mcx_market_prices` 780,578 rows (Motilal) with no index, `mcx_bhav_closes`
780,578, `market_prices` 223,825, `net_positions` 11,306, `mcx_net_positions` 14,711.

## 2. Issues

### Backend / upload / database

| ID | Module | Location | Issue | Root cause | Severity | Impact | Fix | Status |
|---|---|---|---|---|---|---|---|---|
| B1 | Upload / API | `main.py`, all 11 `async def` upload endpoints | The whole app freezes while a file is processed (login and pages time out). | Parsing, DB writes, the MCX rebuild and the bhavcopy download run synchronously inside `async def`, on the server's only event loop. | Critical | API | Run the import in the thread pool. | Verified |
| B2 | Upload / DB | `mcx.py` `rebuild_engine_inputs` | After every MCX import, `mcx_trades` and `mcx_market_prices` are emptied first and refilled ~30 s later; a failure in between leaves MCX P&L at zero, and readers see empty data meanwhile. | `delete_many({})` runs before anything is read or built. | High | DB, data integrity | Build into temporary collections, then swap them in atomically. | Verified |
| B3 | DB | same | Every rebuild re-inserts 780,578 price rows, almost all for contracts the account never held. | Every bhavcopy close since the C/F becomes a price row. | High | DB, CPU, RAM | Keep bhavcopy prices only for contract series the account has (net positions, C/F, R&U, devolvements). | Verified |
| B4 | DB | same + `main.py` | Two overlapping rebuilds store every MCX trade twice (P&L doubles until the next rebuild). | Trade rows have no `_id` and nothing serialises rebuilds. | High | data integrity | One write lock per database. | Fixed |
| B5 | DB | `mcx_market_prices`, `mcx_trades`, `market_prices`, `mcx_bhav_closes` | Full collection scans on every P&L request. | No index matches the engine's queries (`symbol` + `date`, `trade_date`). | High | DB | Add `(symbol, date)` / `(trade_date)` indexes. | Verified |
| B6 | DB | `database.py` `MongoStore`, `main.py` `_with_store` | Every API request opens a new MongoDB connection pool, pings, and runs `create_index`. | A `MongoClient` is created and closed per request; `Backoffice.__init__` creates an index. | Medium | API, DB | One shared client; create indexes once per database per process. | Verified |
| B7 | Upload / DB | `closing_rates.py` `import_report` | NSE/BSE upload writes each Close Rate in its own round trip; the day's rows are deleted before the new ones are inserted. | `update_one` per row; delete-then-insert. | Medium | DB, data integrity | One `bulk_write`; upsert the day's rows, then remove rows no longer in the report. | Verified |
| B8 | Calculation | `mcx_contracts.py` `load` | A request running while another reloads lot sizes can see an empty lot table and fall back to lot size 1. | `LOT_SIZES.clear()` then `.update()`, on every request. | Medium | wrong MCX quantity (rare) | Update in place without emptying. | Verified |
| B9 | Calculation | `mcx.py` devolvement rows | A fractional hand-set lot size (below 1) plus a devolvement crashes the rebuild. | `Decimal` lot stored to MongoDB / multiplied with `float`. | Medium | crash | Convert the lot to `float`. | Fixed |
| B10 | Upload | `expiry_tradebook.py` `load_file` (CLI) | A bad row deletes the day's trades and leaves it empty or partial. | The day is deleted on the first row, before the file is validated. | Medium | data integrity | Validate the whole file, then replace. | Fixed |
| B11 | Upload | `mcx.py` `import_bhavcopy` | Duplicate rows in an MCX bhavcopy fail after the day's settlements were deleted. | No duplicate check; delete before insert. | Medium | data integrity | Reject duplicates in the parser (before any write). | Verified |
| B12 | Upload | `main.py` uploads | No upload size limit: any size is read into memory. | `await file.read()` unbounded. | Medium | RAM | Refuse files over 50 MB (413). | Verified |
| B13 | Upload | `hkkr.py` `_rows` | An HKKR workbook is opened and fully read 3–5 times per upload. | Each format detector loads the whole sheet. | Low (High at 100k rows) | CPU, RAM | Cache the parsed rows per file content. | Fixed |
| B14 | DB | `mcx.py` `_import_hkkr_statement`, rebuild | One `update_one` per C/F position / devolvement. | Writes in a loop. | Low | DB | `bulk_write`. | Fixed |
| B15 | API | parsers (`mcx.py:452`, `hkkr.py`, `opening_pnl.py`, `parse_trade_file`) | A malformed cell returns "503 import failed" instead of a clear 422 message. | `InvalidOperation` / `KeyError` / `IndexError` not converted. | Low | error handling | Convert parser errors to 422 with the message. | Fixed |
| B16 | API | `compare.py` `compare_mismatches` | A database error while computing one broker's P&L is shown as "P&L differs". | `except Exception` treated as a mismatch. | Low | misleading | Only the known "no C/F" errors count; others propagate. | Fixed |
| B17 | DB | `bhavcopy.py`, `mcx.py` `settlement_prices` | Whole documents fetched where 6 fields are used. | No projection. | Low | DB, RAM | Add projections. | Fixed |
| B18 | API | `backoffice.py` `position_rows` | Open-position rows with exactly equal values came back in a different order from one request to the next, so a row could repeat or be skipped between pages. | MongoDB returns grouped rows in no fixed order and the sort had no tie-break. Found while comparing old and new results. | Low | wrong paging (rare) | Ties keep contract order. | Verified |

### Calculation logic

Checked by reading and by the regression snapshot (every daily, monthly, summary and position figure of both
brokers, all exchanges): `broker_pnl.py` FIFO day-lots, `charges.py`, `calibration.py`, expiry settlement,
C/F handling, strike/expiry keying, HKKR sign flip, MCX lots-to-units. **No formula defect found; no formula
is changed.** The only calculation-related defects are B8 and B9 (a crash and a race, not a formula).

### Frontend

| ID | Module | Location | Issue | Root cause | Severity | Impact | Fix | Status |
|---|---|---|---|---|---|---|---|---|
| F1 | Frontend | `ComparePage.jsx` | Dates show green "Every value matches" before the mismatch check has loaded, and for ever if it fails. | `mismatches` starts as `{}`; errors swallowed. | High | wrong information | Treat "not loaded" separately; show the error. | Fixed |
| F2 | Frontend | `ComparePage.jsx`, `NetPositionPage.jsx` | Clicking a second date quickly shows the previous date's rows as if loaded. | The aborted request's `finally` clears the loading flag of the new request. | High | wrong information | Clear only when the request was not aborted. | Fixed |
| F3 | Frontend | `ChargeRatesModal.jsx`, `LotSizesModal.jsx` | An empty field is saved as 0 (a zero charge rate; a removed lot size). | `Number("")` is 0. | Medium | data integrity | Reject empty input. | Fixed |
| F4 | Frontend | `api/client.js` | A network blip or backend restart during token refresh logs the user out. | Any refresh error is treated as a rejected session. | Medium | UX | End the session only on 401/403. | Fixed |
| F5 | Frontend | `McxUploadModal.jsx`, `CfUploadModal.jsx` | The same file cannot be picked again after an import/failure. | The file input keeps its value. | Medium | UX | Reset the input value. | Fixed |
| F6 | Frontend | `ComparePage.jsx` | The whole compare table (hundreds of rows × 13 cells) re-renders on every keystroke and 5–6 times per date click. | Rows built inline on each render. | Medium | rendering | Memoise the rows; defer the search text. | Fixed |
| F7 | Frontend | `BackofficePage.jsx` | Typing a date fires summary + daily requests for each intermediate value. | No debounce on filters. | Medium | API load | Debounce the filter key (250 ms). | Fixed |
| F8 | Frontend | `NetPositionPage.jsx`, `ComparePage.jsx` | An error loading the days list is wiped by the next request. | The table effect clears the shared error. | Low | error handling | Keep the days error separate. | Fixed |
| F9 | Frontend | `pages/backoffice/import-bars/*`, `McxRuModal` | Unused code. | Left over from an older layout. | Low | bundle size | Not removed (rule: do not remove functionality); tree-shaken from the build. | Not changed |
| F10 | Frontend | upload dialogs | No size check before upload; no byte progress. | `fetch` cannot report progress. | Low | UX | Client-side 50 MB check; spinner kept. | Fixed |

### Security

Checked and fine: PBKDF2-SHA256 (600k iterations), short-lived access token in memory, rotating httpOnly
refresh cookie with reuse detection, login throttling, role check on every route, no HTML injection points,
regex search input escaped. Note (not changed): the dev server and backend listen on `0.0.0.0` by design
(LAN use); `COOKIE_SECURE` should be set to true if the app is ever served over HTTPS.
## 3. Results after the fixes

### Correctness

- Every report of both brokers (summary, daily, monthly, open positions, filter options, net position days and
  rows, compare) was saved with the original code and with the new code on the same data: **59 of 59 snapshots
  are identical**. Position pages were compared as sets, because tie order is now fixed (B18).
- MCX on a clone of the Motilal database: daily, summary and all 243 open positions identical after the new
  rebuild.
- Test suite: 106 tests (8 new in `backend/tests/test_audit_fixes.py`). The only failures are the same 4
  errors as before the audit, all from sample files that are not on this machine
  (`backend/data/closing_rates/NETPOSS02112026_FO_B-117.*`).
- No calculation formula was changed.

### Performance (same machine, median of 3; Motilal data gained one trading day between the two runs)

| What | Before | After |
|---|---|---|
| Server answers `/api/health` while a 4 s upload is processed | blocked 4,041 ms | 360 ms |
| MCX rebuild after every MCX import (Motilal clone) | 29,726 ms | 4,644 ms |
| MCX price rows stored (Motilal / HKKR) | 780,578 / 438,999 | 51,808 / 19,224 |
| Motilal MCX summary / daily / monthly / positions | 1,873 / 2,269 / 2,348 / 1,529 ms | 717 / 933 / 864 / 543 ms |
| HKKR MCX summary / daily / monthly / positions | 1,142 / 1,147 / 1,152 / 865 ms | 435 / 428 / 488 / 290 ms |
| Motilal NSE+BSE summary / daily / monthly / positions | 838 / 1,175 / 1,228 / 602 ms | 564 / 1,182 / 1,106 / 398 ms |
| HKKR NSE+BSE summary / daily / monthly / positions | 461 / 590 / 615 / 348 ms | 340 / 498 / 600 / 251 ms |
| Compare mismatch check NSE / BSE / MCX | 1,344 / 968 / 3,479 ms | 1,088 / 638 / 1,441 ms |
| Per-request overhead (connection) | 29 ms | 2 ms |

Not measured: CPU and RAM of the server process, browser rendering time, and imports of files with lakhs of
rows (no such file exists; the largest real reports are a few thousand rows).

### Files changed

Backend: `app/main.py`, `app/database.py`, `app/backoffice.py`, `app/mcx.py`, `app/closing_rates.py`,
`app/bhavcopy.py`, `app/compare.py`, `app/hkkr.py`, `app/mcx_contracts.py`, `app/expiry_tradebook.py`,
new `tests/test_audit_fixes.py`.

Frontend: `api/client.js`, `pages/compare/ComparePage.jsx`, `pages/net-position/NetPositionPage.jsx`,
`pages/net-position/UploadModal.jsx`, `pages/net-position/CfUploadModal.jsx`, `pages/mcx/McxUploadModal.jsx`,
`pages/backoffice/BackofficePage.jsx`, `pages/backoffice/ChargeRatesModal.jsx`,
`pages/backoffice/LotSizesModal.jsx`.

### Indexes

- Added: `mcx_market_prices (symbol, strike, date)`, `mcx_trades (trade_date)`,
  `mcx_bhav_closes (symbol, date)`, `mcx_expiry_closeouts (trade_date)`.
- `market_prices` unique `(exchange, symbol, expiry, strike, option_type, date)`: now created for every
  broker database at first use (HKKR was missing it until today).
- None removed. No index was added to `market_prices` for reads: the engine's price query now names the
  exchange and strikes, so the existing unique index serves it.

### Queries and APIs changed

- Price history (`_price_history`): narrowed to the held contracts' exchange, series and strikes.
- Settlement prices: projections instead of whole documents.
- MCX rebuild: reads each source collection once; bhavcopy closes fetched by held series through an index.
- NSE/BSE import: 2 batched writes instead of one write per contract.
- Uploads: run in the thread pool, one import at a time per broker database, 50 MB limit.
- No endpoint was added, removed or renamed; response shapes are unchanged.

## 4. Remaining issues and recommendations

- **Frontend fixes are not browser-tested.** They build, but I could not log in to click through them.
- **Daily / monthly reports still take 0.4–1.2 s** because each request rebuilds the whole ledger from the
  C/F. The page loads summary, daily and positions in parallel, so the ledger is built three times. A
  per-database ledger cache (dropped on any import) would remove most of that; it was left out because a
  stale cache would show wrong P&L, which needs a careful design.
- **The NSE/BSE upload still downloads the bhavcopy inside the request** (up to 40 s per exchange when the
  exchange site is slow). It no longer freezes the app, but that upload's own spinner waits for it.
- **B4 (write lock) and B9, B10, B13–B17 have no dedicated test**; they are covered only by the existing suite.
- **The lock is per server process.** Run one backend process per database (today port 8002 runs a second one
  for the dev server; two processes importing at the same moment are not serialised).
- **Delete-then-insert remains** in the MCX day import, R&U import, C/F cost import and the NSE/BSE C/F
  import. All validate the file first, so only a database failure in the middle can lose a day.
- **MongoDB runs standalone** (no replica set), so multi-collection imports cannot use transactions.
- **Unused frontend code** (`pages/backoffice/import-bars/*`, `McxRuModal`) was left in place.
- `backend/data/mongo27020` has no scheduled backup; `app/db_dump.py` exists and could be scheduled.
