# Net Position P&L App

A small full-stack app for the NSE / BSE F&O account. Each trading day you upload the broker's daily **net position** report. The app stores every column of it in MongoDB, shows it day by day, and calculates realized and unrealized P&L by day and by month, starting from the Carry Forward (C/F).

Trade files are no longer used. The trade upload, the trade view and the FIFO engine were removed on 5 Nov 2026. The last stored trades are backed up in `backend/data/backups/`.

## Stack
- Backend: FastAPI + PyMongo
- Frontend: React + Vite
- Database: MongoDB Community Server
- Frontend: React + Tailwind CSS v4 + shadcn/ui. `src/components/ui/` = shadcn components (add more with `npx shadcn@latest add <name>`), `src/components/common/` = shared app components, `src/pages/` = one folder per page; theme colours in `src/styles/index.css`. Imports use the `@/` alias for `src/`.

## 1. Start MongoDB
Install MongoDB Community Server and start the MongoDB Server service. MongoDB Compass is optional.

Default URI: `mongodb://localhost:27017/`

## 2. Backend setup

Open a terminal in `backend`:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --reload --port 8002
```

Backend health: http://localhost:8002/api/health  
API docs: http://localhost:8002/docs

## 3. Frontend setup

Open a second terminal in `frontend`:

```powershell
npm install
npm run dev
```

Open the URL printed by Vite, normally http://localhost:5173.

## 4. Daily use
1. Open **Net Position** in the top bar.
2. Click **Upload net position** and choose the day's report: `NETPOSS<ddmmyyyy>_FO_B-117.csv`, `.xls`, or the `.txt` net position. The date comes from the file. NIFTY rows are stored as NSE and SENSEX/BANKEX rows as BSE.
3. Days with a report are highlighted in the date strip. Pick a day and an exchange to see every column of that day's report: Contract, Symbol, Expiry, Strike, Opt, Buy/Sale Qty and Value, Net Qty, Net Value, Avg Rate, Clos Rate, MTM and Exchange. A summary line shows the day's totals.
4. **Backoffice P&L** shows the day-wise and month-wise P&L, and the open positions.

What the import does:
- It checks that each row's Buy − Sale equals its Net Qty and Net Value, and that the rows add up to the report's own totals. No contract may appear twice, and every row needs a Close Rate.
- It refuses a day on or before the C/F date.
- Re-uploading a day replaces it, so a day is never counted twice.
- After importing, it lists weekdays since the previous report that have no report (missing, or a holiday).

## Brokers (Motilal / HKKR)
The app holds two brokers' accounts side by side, with one login.
- **Broker switch** (top bar): every page (Net Position, Backoffice P&L, uploads, C/F, charge rates) works on the chosen broker. The browser sends it as the `X-Broker` header (`MOTILAL`, the default, or `HKKR`).
- **Separate data, same logic:** Motilal uses `MONGODB_DATABASE` (`trade_ingestion`, unchanged). HKKR uses `HKKR_DATABASE` (default `trade_ingestion_hkkr`), with the same collections and the same import, P&L and charge code. Users and sessions stay in the Motilal database, so one login works for both.
- **HKKR setup:** switch to HKKR and import its C/F, C/F P&L and daily net positions, as for Motilal.
- **HKKR files** (`app/hkkr.py`): .xlsx from "HKKR GLOBAL PRIVATE LIMITED", detected from the content.
  - **NSE / BSE** "Client - Scrip Wise Net Position" (e.g. `10412NSE.xlsx`, `10412BSE.xlsx`): upload with **Upload net position**.
  - **MCX** "Days Net Position" (e.g. `01122026_MCX_NP.xlsx`, qty in lots): upload with **Upload MCX net position**.
  - HKKR prints the account from the other side, so every row is checked as printed and then flipped: Buy ↔ Sell (qty and value), and Net Qty, Net Value and Profit/Loss negated. Checked against Motilal's 1 Dec 2026 report: all 186 NSE, 95 BSE and 290 MCX contracts match.
  - **HKKR C/F = its "Arbitrager Statement"** (e.g. `10412_nse_25112026.xlsx`, `10412_bse_25112026.xlsx`, `mcx carry 25112026.xlsx`), one file per exchange, uploaded with **Upload C/F** on the Net Position page (shown for HKKR only; NSE/BSE tab → NSE or BSE statement, MCX tab → MCX statement).
    - The statement of day D lists the positions brought forward *into* D (D's own trades are not in it): Avg Rate = the previous close, Close Price = D's close, Net Profit = D's MTM of the position. So the C/F is dated **D − 1**, carried at the Avg Rate, and the P&L starts from D's net position (upload HKKR's daily files from D on).
    - Flipped like the net positions. Every row is checked (one side only, Buy − Sale = Net, values = qty × Avg Rate (× lot), Close Value, Net Profit; MCX lot sizes via the contract master) and the rows must add up to `** Totals`.
    - Checked on 25 Nov 2026: all 84 NSE, 55 BSE and 289 MCX contracts equal Motilal's open positions at the 24 Nov close.
    - **MCX C/F cost:** the statement gives only the previous close, not the price each position was opened at. `POST /api/mcx/carry-forward/cost/from-motilal` (HKKR only) copies Motilal's open first-in-first-out lots at the HKKR C/F date into HKKR's `mcx_cf_costs` (`app/hkkr_costs.py`). It is the same account, and Motilal is read, never written. With the cost in place, realized, unrealized and every other daily MCX figure equal Motilal's (checked 25 Nov – 1 Dec 2026). Run it again after re-importing the HKKR MCX C/F.
  - An HKKR file is refused under Motilal and a Motilal file under HKKR. An NSE/BSE file is refused under MCX and the other way round.
  - The MTM / Profit-Loss column is defined differently by each broker. It is stored as printed (flipped), but the Compare page doesn't use it to decide Match.
- **Compare** page: pick an exchange and a date.
  - The date strip shows which brokers uploaded that day.
  - Net position totals and the day's Backoffice P&L appear side by side (HKKR − Motilal).
  - Every contract is matched as Match, Different (the differing cells show Δ), Only Motilal or Only HKKR.
  - API: `GET /api/compare/days`, `GET /api/compare/net-positions?exchange=&trade_date=`, `GET /api/compare/pnl?exchange=&trade_date=`.

## MCX lot sizes (contract master)
MCX net positions give quantities in lots; the P&L engine needs lots × lot size (`app/mcx_contracts.py`).
- **Where the lot sizes come from:**
  - **Seed:** MCX contract specs, each checked against the broker's MTM or the MCX bhavcopy turnover.
  - **The `mcx_lot_sizes` collection:** lot sizes set by hand or learned from files. It is kept in the Motilal database and shared by both brokers. A stored lot size overrides the seed.
- **A new commodity needs no code change.** On import, an unknown commodity is learned:
  - **From a net position (Motilal or HKKR):** its open rows prove the lot size, since MTM = Net Value + Net Qty × ClosRate × lot. The value must agree on every row. Examples: ELECDMBL 50 and NATGASLITE 500 (21 Dec 2026).
  - **From an MCX bhavcopy:** turnover ÷ (lots × high) ≤ lot ≤ turnover ÷ (lots × low) for every traded future. The lot size is learned when exactly one whole number fits.
  - **Squared-off rows only:** a commodity seen only in squared-off rows is imported without a lot size, because its P&L (sell − buy value) doesn't depend on it. It takes the lot size once that is known.
- **A file that contradicts a known lot size is refused** (for example, if MCX changed it). Update it under **Backoffice → MCX → MCX lot sizes** (`GET`/`POST /api/mcx/lot-sizes`).
- **C/F R&U report:** a new commodity's multiplier is taken from its rows (Close Value ÷ (Unrealised Qty × Close Rate)).

## Login and roles
Every `/api` route except `/api/health` needs a signed-in user (`backend/app/auth.py`).

| Role | Can do |
|---|---|
| admin | Everything, plus the **Users** page (add users, change role, reset password, disable) |
| operator | View, and every import / upload / LTP change |
| viewer | View only (GET requests; any change is refused with 403) |

- **Access token**: JWT, 15 minutes (`ACCESS_TOKEN_MINUTES`). The frontend keeps it in memory and sends `Authorization: Bearer <token>` on every request.
- **Refresh token**: JWT, 7 days (`REFRESH_TOKEN_DAYS`), in an httpOnly, SameSite=Strict cookie limited to `/api/auth`. It is rotated on every use and recorded in `refresh_tokens`. Reusing an old one ends that login session.
- Changing a user's password, role or status signs them out everywhere at once. 5 failed sign-ins (per username and IP) lock sign-in for 15 minutes.
- `backend/.env` needs `JWT_SECRET` (32+ random characters; the backend refuses to start without it). Changing it signs everyone out. Set `COOKIE_SECURE=true` when the site is served over HTTPS.

First admin (then manage users from the app):

```powershell
cd backend
.venv\Scripts\python -m app.create_user admin --role admin          # asks for the password
.venv\Scripts\python -m app.create_user admin --reset               # forgotten password: set a new one
```

Endpoints: `POST /api/auth/login`, `POST /api/auth/refresh`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/change-password`; admin: `GET/POST /api/users`, `PATCH /api/users/{username}`.

## MongoDB collections
Database: `trade_ingestion`
- `carry_forward`: opening positions from the C/F report (Net Qty at Close Rate).
- `net_positions`: one document per contract and day, `_id` `<date>|<exchange>|<symbol>|<expiry>|<strike>|<opt>`. It holds every report column (`buy_qty`, `buy_value`, `sell_qty`, `sell_value`, `net_qty`, `net_value`, `avg_rate`, `close_rate`, `mtm`, `report_exchange`, `group`) plus `trade_date`, `exchange`, `client`, `source_file` and `source_line`.
- `market_prices`: the price used for unrealized P&L per contract and date. Each day's Close Rate is stored as `BROKER_CLOSE`; a manual LTP set on the Open positions tab is stored as `MANUAL`.

## P&L (broker method, account level)
The calculation is in `backend/app/broker_pnl.py` and `backend/app/backoffice.py`. All terminals are pooled per contract; there is no client-wise P&L.

| Figure | Calculation |
|---|---|
| Buy Value / Sell Value | The day's Buy / Sale Value from the net position report |
| C/F Opening | Carry Forward positions at Close Rate (long counts as bought value, short as sold value). Reported separately. |
| Net Value | Sell Value − Buy Value, as in the broker report. Cash flow, not P&L. |
| Realized P&L | Per contract per day: open positions are a FIFO queue of day-lots (each day's leftover buys or sells is one lot at that day's average price). The day's opposite side closes the oldest lots first at the day's average opposite price, the rest of the day matches at average price, and the leftover becomes a new lot. On expiry day, anything still open is settled at the bhavcopy settlement value and realized. The C/F is split into FIFO lots in `cf_lots`: the position held before the C/F date, plus what that date added at its average price. The split is built once from the C/F date's trades with `scripts/build_cf_lots.py`, and each contract's lots must add up to the C/F qty and the broker cost. With this, the app matched the broker's 2 Nov report on all 275 contracts, both realised (44,43,272.85) and unrealised (−6,58,204.64). |
| Unrealized P&L | Open qty at the end of the as-of date at average cost, marked to that day's Close Rate |
| Day / Month / Total P&L (MTM) | Realized + change in unrealized over the day / month / period |

- **Carry Forward (month-to-month cycle):** import the broker's *Clientwise Net Position* report (e.g. `backend/data/carry_forward/NFO_NETPOSITION_30102026.txt`) with **Import C/F file** on the Backoffice page. Each non-zero Net Qty becomes an opening position at the Close Rate. Re-importing replaces the previous C/F. Later months need no new C/F: positions carry forward automatically.
- **Broker P&L as on the C/F date (cumulative P&L):** import the broker's P&L report for the C/F date (e.g. `backend/data/carry_forward/MOP117_30-10-2026.csv`) with **Import C/F P&L file** (`POST /api/backoffice/opening-pnl`). It's stored in `opening_pnl` (one row per contract, every column) and `opening_pnl_summary` (TOTALS and charges).
  - Each row must add up: Realised P&L = Sell − Buy, Close Value = Qty × Close Rate, MTM = Realised + Unrealised P&L With CloseRate. The rows must also match the TOTALS row.
  - Its open positions must be exactly the C/F: the same contracts, Net Qty and Close Rate.
  - The C/F positions are then carried at the broker's **original average cost** (Unrealised Buy Value for a long, Unrealised Sell Value for a short) instead of the C/F Close Rate. Realized and unrealized are measured the broker's way.
  - **Cumulative P&L** = the report's Realised P&L + realized since the C/F + unrealized now (at original cost).
  - Day and period MTM don't change. Day MTM = realized + unrealized − the previous close's unrealized, and the C/F date's unrealized is the report's Unrealised P&L With CloseRate. Charges are shown but not deducted.
- **Current cycle:** the C/F is as of 30 Oct 2026, and the first net position is 2 Nov 2026. Broker P&L as on 30 Oct: realised −22,71,392.55, unrealised 15,53,921.46, MTM −7,17,471.09 (charges −4,05,827.29).
- **LTP:** the latest Close Rate up to the as-of date. A manual LTP overrides it, and **Reset** brings the Close Rate back. A contract that didn't trade on a day isn't in that day's report, so it keeps its last price (or the C/F Close Rate) until you set an LTP.
- **API:**
  - `GET /api/net-positions?exchange=&trade_date=&search=&sort=&order=`
  - `GET /api/net-positions/days`
  - `POST /api/net-positions` (upload)
  - `GET /api/backoffice/{options,summary,daily,monthly,positions,carry-forward,closing-rates}`
  - `POST /api/backoffice/carry-forward`
  - `PUT` and `DELETE /api/backoffice/ltp`

**Broker P&L check (calibration):** the C/F lots before the C/F date aren't in any file, so when an old C/F position is partly closed, the broker may close a pre-C/F lot at a different cost. Quantities and totals still match. Uploading the broker's daily "Realised & Unrealised" report with **Check with broker P&L** (`POST /api/backoffice/broker-pnl`, `.XLS` or `.csv`, applied oldest day first) splits off the C/F part closed that day at the broker's cost. The difference moves to the rest of that lot, so the C/F total is unchanged (`app/calibration.py`). With the reports for 2 to 5 Nov, all four days match the broker contract by contract. Before the first calibration, the lots were backed up to `backend/data/backups/cf_lots_before_calibration.json`.

**Bhavcopy (closing rates and expiry):** uploading a day's net position also downloads that day's NSE and BSE F&O bhavcopy (UDiFF: `BhavCopy_NSE_FO_0_0_0_<YYYYMMDD>_F_0000.csv.zip`, `BhavCopy_BSE_FO_..._F_0000.CSV`, saved in `backend/data/bhavcopy/`). You can also use `POST /api/bhavcopy/fetch?trade_date=` or upload one with `POST /api/bhavcopy`.
- Its `ClsPric` equals the broker's Close Rate. It's stored in `market_prices` as `BHAVCOPY` and never overwrites a net position Close Rate or a manual LTP. This means contracts that didn't trade are still marked to the day's close.
- On expiry day, `SttlmPric` is the underlying's final settlement price. Options settle at intrinsic value (CE max(0, S − K), PE max(0, K − S)), and futures at `SttlmPric`. These are stored in `settlements`.

## Tests
From `backend`:

```powershell
.venv\Scripts\python -m unittest discover -s tests
```

The Mongo tests use temporary databases and are skipped when MongoDB is not running.

## Database backup / restore (one file)
From the `backend` folder (uses `MONGODB_URI` / `MONGODB_DATABASE` from `.env`):

```powershell
# Export every collection (data + indexes) to one compressed file in data\db_dumps\
.venv\Scripts\python -m app.db_dump export

# Restore that file into the database (replaces each collection in the file)
.venv\Scripts\python -m app.db_dump import data\db_dumps\trade_ingestion_YYYYMMDD_HHMM.bson.gz
```

Options: `--out <file>` (export path), `--db <name>` / `--uri <uri>` (another database or server), `--keep` (import without replacing existing collections).
The dump contains client data: `backend/data/` is git-ignored, so share the file privately rather than through the repository.