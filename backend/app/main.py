import threading
from collections import defaultdict
from datetime import date

from bson import ObjectId
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .auth import require_login, router as auth_router, users_router
from .brokers import BROKERS, BrokerMiddleware, broker_database, broker_list, current_broker
from .hkkr import is_hkkr_report, is_hkkr_statement
from .backoffice import DAILY_SORT_FIELDS, MONTHLY_SORT_FIELDS, POSITION_SORT_FIELDS, ReportFilters
from .carry_forward import CarryForwardError
from .compare import EXCHANGES as COMPARE_EXCHANGES, compare_days, compare_mismatches, compare_net_positions, compare_pnl
from .closing_rates import ROW_SORT_FIELDS, ClosingRateError
from .config import CORS_ORIGINS
from .bhavcopy import BhavcopyError
from .database import MongoStore
from .charges import ChargeRateStore
from .mcx import NP_SORT_FIELDS, McxChargeStore
from .opening_pnl import OpeningPnlError

# Every route needs a signed-in user (see app/auth.py); viewers may only use GET.
app = FastAPI(title="Net Position P&L API", version="2.0.0", dependencies=[Depends(require_login)])
# The broker of the request (X-Broker header: MOTILAL, the default, or HKKR) picks its database.
app.add_middleware(BrokerMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_router)
app.include_router(users_router)


def make_json_safe(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {key: make_json_safe(item) for key, item in value.items() if key != "_id"}
    if isinstance(value, list):
        return [make_json_safe(item) for item in value]
    return value


@app.get("/api/health")
def health():
    store = MongoStore()
    try:
        store.ping()
        return {"api": "ok", "mongodb": "connected"}
    except Exception:
        return {"api": "ok", "mongodb": "disconnected"}
    finally:
        store.close()


# --------------------------------------------------------------------------
# Brokers and the daily Motilal / HKKR comparison
# --------------------------------------------------------------------------

@app.get("/api/brokers")
def brokers():
    return broker_list()


def _check_broker_file(content):
    """A net position goes to its own broker: HKKR's .xlsx only to HKKR, Motilal's reports only to Motilal."""
    hkkr = is_hkkr_report(content)
    if current_broker() == "HKKR" and not hkkr:
        raise HTTPException(status_code=422, detail="This is not an HKKR net position (HKKR GLOBAL .xlsx), and the "
                                                    "broker is set to HKKR. Switch to Motilal to upload a Motilal file.")
    if current_broker() != "HKKR" and hkkr:
        raise HTTPException(status_code=422, detail="This is an HKKR net position. Switch the broker (top bar) to "
                                                    "HKKR to upload it.")


def _with_all_brokers(action, error_prefix):
    """``action({broker: MongoStore})`` with every broker's database (read only)."""
    stores = {}
    try:
        for broker in BROKERS:
            stores[broker] = MongoStore(broker_database(broker))
            stores[broker].ensure_indexes_once()
        return jsonable_encoder(make_json_safe(action(stores)))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"{error_prefix}: {exc}") from exc
    finally:
        for store in stores.values():
            store.close()


def _compare_exchange(exchange):
    exchange = (exchange or "").upper().strip()
    if exchange not in COMPARE_EXCHANGES:
        raise HTTPException(status_code=400, detail=f"exchange must be one of {', '.join(COMPARE_EXCHANGES)}.")
    return exchange


@app.get("/api/compare/days")
def compare_broker_days():
    return _with_all_brokers(compare_days, "Unable to read the brokers' days")


@app.get("/api/compare/net-positions")
def compare_broker_net_positions(exchange: str = Query(..., max_length=3), trade_date: date = Query(...)):
    exchange = _compare_exchange(exchange)
    return _with_all_brokers(lambda stores: compare_net_positions(stores, exchange, trade_date.isoformat()),
                             "Unable to compare the net positions")


@app.get("/api/compare/mismatches")
def compare_broker_mismatches(exchange: str = Query(..., max_length=3)):
    exchange = _compare_exchange(exchange)
    return _with_all_brokers(lambda stores: compare_mismatches(stores, exchange), "Unable to compare the brokers' days")


@app.get("/api/compare/pnl")
def compare_broker_pnl(exchange: str = Query(..., max_length=3), trade_date: date = Query(...)):
    exchange = _compare_exchange(exchange)
    return _with_all_brokers(lambda stores: compare_pnl(stores, exchange, trade_date.isoformat()),
                             "Unable to compare the P&L")


# --------------------------------------------------------------------------
# Daily net positions and Backoffice P&L
# --------------------------------------------------------------------------

def _optional_exchange(exchange):
    if not exchange:
        return None
    exchange = exchange.upper().strip()
    if exchange not in {"NSE", "BSE"}:
        raise HTTPException(status_code=400, detail="Only NSE and BSE are supported.")
    return exchange


def report_filters(
    exchange: str | None = Query(None, max_length=3),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    symbol: str | None = Query(None, max_length=100),
    instrument: str | None = Query(None, max_length=50),
) -> ReportFilters:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="'From' date must be on or before 'To' date.")
    return ReportFilters(
        exchange=_optional_exchange(exchange),
        date_from=date_from.isoformat() if date_from else None,
        date_to=date_to.isoformat() if date_to else None,
        symbol=(symbol or "").strip() or None,
        instrument=(instrument or "").strip() or None,
    )


MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# One import / rebuild at a time per broker database: two at once would interleave their delete + insert steps.
_write_locks = defaultdict(threading.Lock)


async def _read_upload(file):
    """The uploaded file's bytes; refuses a file over MAX_UPLOAD_BYTES instead of reading it all into memory."""
    try:
        chunks, size = [], 0
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"The file is larger than {MAX_UPLOAD_BYTES // 1024 // 1024} MB; "
                                                            "a broker report is far smaller. Check the file.")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        await file.close()


def _with_store(action, error_prefix, write=False):
    """``action(store)`` on the request's broker database. ``write``: an import or rebuild, serialised per
    database. Upload endpoints call this through the thread pool, so a long import does not stop the server
    from answering other requests."""
    database = broker_database()
    store = MongoStore(database)
    try:
        store.ensure_indexes_once()
        store.contracts.load()  # MCX lot sizes (tiny table): learned / hand-set ones from any process
        if write:
            with _write_locks[database]:
                return jsonable_encoder(action(store))
        return jsonable_encoder(action(store))
    except HTTPException:
        raise
    except (ValueError, KeyError, IndexError, ArithmeticError) as exc:
        if write:  # a cell or value the parser could not read: the input's fault, not the server's
            raise HTTPException(status_code=422, detail=f"{error_prefix}: a value could not be read "
                                                        f"({type(exc).__name__}: {exc}).") from exc
        raise HTTPException(status_code=503, detail=f"{error_prefix}: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"{error_prefix}: {exc}") from exc
    finally:
        store.close()


@app.get("/api/backoffice/options")
def backoffice_options(exchange: str | None = Query(None, max_length=3)):
    exchange = _optional_exchange(exchange)
    return _with_store(
        lambda store: store.backoffice.filter_options(exchange),
        "Unable to load Backoffice filters",
    )


@app.get("/api/backoffice/summary")
def backoffice_summary(filters: ReportFilters = Depends(report_filters)):
    return _with_store(lambda store: store.backoffice.summary(filters), "Unable to load P&L summary")


@app.get("/api/backoffice/daily")
def backoffice_daily(
    filters: ReportFilters = Depends(report_filters),
    sort: str = Query("date"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    if sort not in DAILY_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(
        lambda store: store.backoffice.daily(filters, sort, order, limit, skip),
        "Unable to load day-wise P&L",
    )


@app.get("/api/backoffice/monthly")
def backoffice_monthly(
    filters: ReportFilters = Depends(report_filters),
    sort: str = Query("month"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    if sort not in MONTHLY_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(
        lambda store: store.backoffice.monthly(filters, sort, order, limit, skip),
        "Unable to load month-wise P&L",
    )


@app.get("/api/backoffice/carry-forward")
def carry_forward_status():
    return _with_store(lambda store: store.backoffice.carry_forward.status(), "Unable to read Carry Forward")


@app.post("/api/backoffice/carry-forward")
async def carry_forward_import(file: UploadFile = File(...)):
    """Import a broker net position report as the Carry Forward (replaces the previous C/F).
    HKKR: its NSE or BSE "Arbitrager Statement" (.xlsx), replacing that exchange's C/F."""
    if not file.filename or not file.filename.lower().endswith((".txt", ".csv", ".prn", ".xlsx")):
        raise HTTPException(status_code=400, detail="Upload the net position report (.txt), or HKKR's statement (.xlsx).")
    content = await _read_upload(file)
    await run_in_threadpool(_check_broker_file, content)
    hkkr_statement = await run_in_threadpool(is_hkkr_statement, content)
    if current_broker() == "HKKR" and not hkkr_statement:
        raise HTTPException(status_code=422, detail="The HKKR Carry Forward is its Arbitrager Statement .xlsx "
                                                    "(e.g. 10412_nse_25112026.xlsx); this file is not one.")

    def action(store):
        try:
            if hkkr_statement:
                return store.backoffice.carry_forward.import_hkkr_statement(content, file.filename)
            return store.backoffice.carry_forward.import_report(content.decode("utf-8", errors="replace"), file.filename)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"Carry Forward not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "Carry Forward import failed", True)


# --------------------------------------------------------------------------
# MCX (kept separate from NSE / BSE)
# --------------------------------------------------------------------------

@app.get("/api/mcx/carry-forward")
def mcx_carry_forward_status():
    return _with_store(lambda store: store.mcx.status(), "Unable to read the MCX Carry Forward")


@app.get("/api/mcx/carry-forward/positions")
def mcx_carry_forward_positions(
    search: str | None = Query(None, max_length=100),
    sort: str = Query("contract", pattern="^(contract|qty|close_rate|value|unrealised_closing_pnl)$"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
):
    return _with_store(lambda store: store.mcx.rows((search or "").strip(), sort, order),
                       "Unable to read the MCX Carry Forward")


@app.post("/api/mcx/carry-forward")
async def mcx_carry_forward_import(file: UploadFile = File(...), as_of: date | None = Query(None)):
    """Import the broker's MCX Realised & Unrealised report of the C/F date as the MCX Carry Forward.

    ``as_of`` is the C/F date, needed only when the file carries no date of its own."""
    if not file.filename or not file.filename.lower().endswith((".xls", ".xlsx", ".txt", ".csv", ".tsv")):
        raise HTTPException(status_code=400, detail="Upload the MCX Realised & Unrealised report (.xls).")
    content = await _read_upload(file)
    await run_in_threadpool(_check_broker_file, content)
    if current_broker() == "HKKR" and not await run_in_threadpool(is_hkkr_statement, content):
        raise HTTPException(status_code=422, detail="The HKKR MCX Carry Forward is its Arbitrager Statement .xlsx "
                                                    "(e.g. mcx carry 25112026.xlsx); this file is not one.")

    def action(store):
        try:
            result = store.mcx.import_report(content, file.filename, as_of.isoformat() if as_of else None)
            store.rebuild_mcx()
            return result
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX Carry Forward not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX Carry Forward import failed", True)


@app.post("/api/carry-forward/cost/from-motilal")
def carry_forward_cost_from_motilal():
    """HKKR only: the cost of its NSE / BSE C/F = Motilal's open FIFO lots at the HKKR C/F date (same account;
    HKKR's statement only shows the previous close). Motilal is read, never written."""
    if current_broker() != "HKKR":
        raise HTTPException(status_code=422, detail="This copies Motilal's cost into HKKR; switch the broker to HKKR.")
    from .hkkr_costs import copy_cf_cost

    def action(store):
        reference = MongoStore(broker_database("MOTILAL"))
        try:
            return make_json_safe(copy_cf_cost(reference, store))
        except OpeningPnlError as exc:
            raise HTTPException(status_code=422, detail=f"C/F cost not copied: {exc}") from exc
        finally:
            reference.close()

    return _with_store(action, "C/F cost copy failed", True)


@app.post("/api/mcx/carry-forward/cost/from-motilal")
def mcx_carry_forward_cost_from_motilal():
    """HKKR only: the cost of its MCX C/F = Motilal's open FIFO lots at the HKKR C/F date (same account; HKKR's
    statement only shows the previous close). Motilal is read, never written."""
    if current_broker() != "HKKR":
        raise HTTPException(status_code=422, detail="This copies Motilal's cost into HKKR; switch the broker to HKKR.")
    from .hkkr_costs import copy_mcx_cf_cost

    def action(store):
        reference = MongoStore(broker_database("MOTILAL"))
        try:
            result = copy_mcx_cf_cost(reference, store)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX C/F cost not copied: {exc}") from exc
        finally:
            reference.close()
        store.rebuild_mcx()
        return result

    return _with_store(action, "MCX C/F cost copy failed", True)


@app.get("/api/mcx/carry-forward/cost")
def mcx_carry_forward_cost_status():
    return _with_store(lambda store: store.mcx_cf_costs.check(), "Unable to read the MCX C/F cost")


@app.post("/api/mcx/carry-forward/cost")
async def mcx_carry_forward_cost_import(file: UploadFile = File(...)):
    """The MCX R&U report of the C/F date: the broker's original cost of each C/F position, so Realised and
    Unrealised split as in the broker's R&U (the C/F quantities stay those of the imported C/F)."""
    content = await _read_upload(file)

    def action(store):
        try:
            return store.mcx_cf_costs.import_report(content, file.filename)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX C/F cost not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX C/F cost import failed", True)


@app.get("/api/mcx/net-positions/days")
def mcx_net_position_days():
    return _with_store(lambda store: store.mcx_daily.days(), "Unable to read MCX net position days")


@app.get("/api/mcx/net-positions")
def mcx_net_positions(
    trade_date: date = Query(...),
    search: str | None = Query(None, max_length=100),
    sort: str = Query("line"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    limit: int = Query(100, ge=1, le=1000),
    skip: int = Query(0, ge=0),
):
    if sort not in NP_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(
        lambda store: make_json_safe(store.mcx_daily.rows(trade_date.isoformat(), (search or "").strip(), sort, order, limit, skip)),
        "Unable to read the MCX net position")


@app.post("/api/mcx/net-positions")
async def mcx_net_position_import(file: UploadFile = File(...), as_of: date | None = Query(None)):
    """Import one day's MCX Clientwise Net Position (replaces that day) and rebuild the engine input."""
    if not file.filename or not file.filename.lower().endswith((".xls", ".xlsx", ".txt", ".csv", ".tsv")):
        raise HTTPException(status_code=400, detail="Upload the day's MCX net position (.txt, .xls, .xlsx or .csv).")
    content = await _read_upload(file)
    await run_in_threadpool(_check_broker_file, content)

    def action(store):
        try:
            result = store.mcx_daily.import_report(content, file.filename, as_of.isoformat() if as_of else None)
            store.rebuild_mcx()
            return result
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX net position not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX net position import failed", True)


@app.get("/api/mcx/ru-closes")
def mcx_ru_close_days():
    return _with_store(lambda store: store.mcx_ru.days(), "Unable to read the MCX R&U days")


@app.post("/api/mcx/ru-closes")
async def mcx_ru_close_import(file: UploadFile = File(...), as_of: date | None = Query(None)):
    """Import one day's MCX Realised & Unrealised report: Close Rates of all open contracts that day,
    and a check of the app's open quantities against the broker's."""
    if not file.filename or not file.filename.lower().endswith((".xls", ".xlsx", ".txt", ".csv", ".tsv")):
        raise HTTPException(status_code=400, detail="Upload the day's MCX Realised & Unrealised report (.xls or .csv).")
    content = await _read_upload(file)

    def action(store):
        try:
            result = store.mcx_ru.import_report(content, file.filename, as_of.isoformat() if as_of else None)
            store.rebuild_mcx()
            result["check"] = store.mcx_ru.check_positions(store.mcx_backoffice, result["date"])
            return make_json_safe(result)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX R&U report not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX R&U import failed", True)


# MCX P&L by the NSE / BSE engine (broker method, day-lots FIFO, expiry settlement).
def mcx_filters(
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    symbol: str | None = Query(None, max_length=100),
    instrument: str | None = Query(None, max_length=50),
) -> ReportFilters:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="'From' date must be on or before 'To' date.")
    return ReportFilters(exchange="MCX", date_from=date_from.isoformat() if date_from else None,
                         date_to=date_to.isoformat() if date_to else None,
                         symbol=(symbol or "").strip() or None, instrument=(instrument or "").strip() or None)


@app.get("/api/mcx/backoffice/options")
def mcx_backoffice_options():
    return _with_store(lambda store: store.mcx_backoffice.filter_options(), "Unable to read MCX filters")


@app.get("/api/mcx/backoffice/summary")
def mcx_backoffice_summary(filters: ReportFilters = Depends(mcx_filters)):
    return _with_store(lambda store: store.mcx_backoffice.summary(filters), "Unable to build the MCX P&L summary")


@app.get("/api/mcx/backoffice/daily")
def mcx_backoffice_daily(filters: ReportFilters = Depends(mcx_filters), sort: str = Query("date"),
                         order: str = Query("desc", pattern="^(asc|desc)$"),
                         limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0)):
    if sort not in DAILY_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(lambda store: store.mcx_backoffice.daily(filters, sort, order, limit, skip),
                       "Unable to build the MCX day-wise P&L")


@app.get("/api/mcx/backoffice/monthly")
def mcx_backoffice_monthly(filters: ReportFilters = Depends(mcx_filters), sort: str = Query("month"),
                           order: str = Query("desc", pattern="^(asc|desc)$"),
                           limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0)):
    if sort not in MONTHLY_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(lambda store: store.mcx_backoffice.monthly(filters, sort, order, limit, skip),
                       "Unable to build the MCX month-wise P&L")


@app.get("/api/mcx/backoffice/positions")
def mcx_backoffice_positions(filters: ReportFilters = Depends(mcx_filters), as_of: date | None = Query(None),
                             sort: str = Query("unrealized_pnl"), order: str = Query("asc", pattern="^(asc|desc)$"),
                             limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0)):
    if sort not in POSITION_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(lambda store: store.mcx_backoffice.position_rows(
        filters, as_of.isoformat() if as_of else None, sort, order, limit, skip), "Unable to load MCX open positions")


@app.get("/api/mcx/bhavcopy")
def mcx_bhavcopy_status():
    return _with_store(lambda store: make_json_safe(store.mcx_settlements.status()), "Unable to read MCX bhavcopy status")


@app.post("/api/mcx/bhavcopy")
async def mcx_bhavcopy_upload(file: UploadFile = File(...)):
    """Upload the MCX bhavcopy (.csv from mcxindia.com) of a day: the Close of every contract that day
    (closing prices of the open positions) and the settlement prices of contracts expiring that day."""
    content = await _read_upload(file)

    def action(store):
        try:
            result = store.mcx_settlements.import_bhavcopy(content, file.filename)
            store.rebuild_mcx()
            return make_json_safe(result)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX bhavcopy not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX bhavcopy import failed", True)


@app.get("/api/mcx/devolvements")
def mcx_devolvements():
    return _with_store(lambda store: make_json_safe(store.mcx_devolve.rows()), "Unable to read MCX devolvements")


@app.post("/api/mcx/devolvements/trade-file")
async def mcx_devolve_trade_file(file: UploadFile = File(...)):
    """Upload an option expiry day's MCX trade-wise file (MCX_B-117_DDMMYYYY.csv): the ITM options open at
    expiry (that day's net position minus the exchange trades) devolve into the underlying futures."""
    content = await _read_upload(file)

    def action(store):
        try:
            store.rebuild_mcx()  # futures closes of the day, broker first
            result = store.mcx_devolve.import_trade_file(content, file.filename, store.mcx_futures_close)
            store.rebuild_mcx()
            return make_json_safe(result)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX trade file not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "MCX trade file import failed", True)


class McxPositionEvent(BaseModel):
    date: date
    underlying: str
    kind: str = Field("DEVOLVE", description="DEVOLVE (ITM options -> futures) or DELIVERY (delivery allocation)")
    symbol: str | None = Field(None, description="Futures contract (DELIVERY); DEVOLVE uses the nearest futures")
    lots: int | None = Field(None, description="Net lots (+ bought / - sold); or give buy_lots / sell_lots")
    buy_lots: int = 0
    sell_lots: int = 0
    note: str | None = None


@app.post("/api/mcx/devolvements")
def mcx_position_event(body: McxPositionEvent):
    """Futures lots bought / sold at the day's futures close by an event the daily net position does not
    show: ITM option devolvement or an MCX delivery allocation. Zero lots delete the entry."""
    def action(store):
        try:
            buy, sell = (max(body.lots, 0), max(-body.lots, 0)) if body.lots is not None else (body.buy_lots, body.sell_lots)
            result = store.mcx_devolve.set_entry(body.date.isoformat(), body.underlying, buy, sell, body.kind.upper(),
                                                 body.symbol, body.note)
            store.rebuild_mcx()
            return make_json_safe(result)
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX position event not saved: {exc}") from exc

    return _with_store(action, "MCX position event failed", True)


class McxLotSize(BaseModel):
    underlying: str = Field(max_length=30)
    lot_size: float = Field(ge=0, description="Quantity of one lot in the price unit; 0 removes a hand-set lot size")
    note: str | None = Field(None, max_length=200)


@app.get("/api/mcx/lot-sizes")
def mcx_lot_sizes():
    """The MCX contract master: lot size of every known commodity, and where it came from."""
    return _with_store(lambda store: make_json_safe(store.contracts.rows()), "Unable to read MCX lot sizes")


@app.post("/api/mcx/lot-sizes")
def mcx_set_lot_size(body: McxLotSize):
    """Add or change a commodity's lot size (e.g. a contract MCX has just launched); the MCX P&L is rebuilt."""
    def action(store):
        try:
            result = store.contracts.set(body.underlying, body.lot_size, body.note)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"MCX lot size not saved: {exc}") from exc
        store.rebuild_mcx()
        return make_json_safe(result)

    return _with_store(action, "MCX lot size failed", True)


class McxFinalPrice(BaseModel):
    symbol: str
    price: float = Field(description="Final settlement price; 0 deletes it")
    note: str | None = None


@app.get("/api/mcx/final-prices")
def mcx_final_prices():
    return _with_store(lambda store: make_json_safe(store.mcx_settlements.final_prices()), "Unable to read MCX final prices")


@app.post("/api/mcx/final-prices")
def mcx_final_price(body: McxFinalPrice):
    """The exchange's final settlement price of a contract (e.g. a base metal's Due Date Rate)."""
    def action(store):
        try:
            return make_json_safe(store.mcx_settlements.set_final_price(body.symbol.strip().upper(), body.price, body.note))
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX final price not saved: {exc}") from exc

    return _with_store(action, "MCX final price failed", True)


class McxChargeRates(BaseModel):
    rates: dict[str, float] = Field(description="Rupees per crore of turnover (gst_pct: percent); only the rates to change")


@app.get("/api/mcx/charge-rates")
def mcx_charge_rates():
    return _with_store(lambda store: make_json_safe(McxChargeStore(store.db).status()), "Unable to read MCX charge rates")


@app.post("/api/mcx/charge-rates")
def mcx_set_charge_rates(body: McxChargeRates):
    def action(store):
        try:
            return make_json_safe(McxChargeStore(store.db).set_rates(body.rates))
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"MCX charge rates not saved: {exc}") from exc

    return _with_store(action, "MCX charge rates failed", True)


@app.get("/api/backoffice/charge-rates")
def charge_rates():
    """NSE / BSE charge rates (rupees per crore of turnover)."""
    return _with_store(lambda store: make_json_safe(ChargeRateStore(store.db).status()), "Unable to read charge rates")


@app.post("/api/backoffice/charge-rates")
def set_charge_rates(body: McxChargeRates):
    def action(store):
        try:
            return make_json_safe(ChargeRateStore(store.db).set_rates(body.rates))
        except CarryForwardError as exc:
            raise HTTPException(status_code=422, detail=f"Charge rates not saved: {exc}") from exc

    return _with_store(action, "Charge rates failed", True)


@app.get("/api/backoffice/opening-pnl")
def opening_pnl_status():
    return _with_store(lambda store: make_json_safe(store.backoffice.opening_pnl.summary() or {}),
                       "Unable to read the C/F P&L report")


@app.post("/api/backoffice/opening-pnl")
async def opening_pnl_import(file: UploadFile = File(...)):
    """Import the broker's P&L report as on the C/F date (realised / unrealised at original cost)."""
    if not file.filename or not file.filename.lower().endswith((".csv", ".xls")):
        raise HTTPException(status_code=400, detail="Upload the broker's P&L report (.csv or .XLS), e.g. MOP117_30-10-2026.csv.")
    content = await _read_upload(file)

    def action(store):
        try:
            return make_json_safe(store.backoffice.opening_pnl.import_report(content, file.filename))
        except OpeningPnlError as exc:
            raise HTTPException(status_code=422, detail=f"P&L report not imported: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "P&L report import failed", True)


@app.get("/api/bhavcopy")
def bhavcopy_status():
    return _with_store(lambda store: make_json_safe(store.backoffice.bhavcopy.status()), "Unable to read bhavcopy status")


@app.post("/api/bhavcopy/fetch")
def bhavcopy_fetch(trade_date: date = Query(...)):
    """Download the NSE and BSE F&O bhavcopy of a day: closing rates and expiry settlement prices."""
    def action(store):
        return make_json_safe(store.backoffice.bhavcopy.fetch(trade_date.isoformat()))
    return _with_store(action, "Bhavcopy download failed", True)


@app.post("/api/bhavcopy")
async def bhavcopy_upload(file: UploadFile = File(...), exchange: str | None = Query(None, max_length=3)):
    """Upload a UDiFF F&O bhavcopy (.csv or .zip) when it cannot be downloaded."""
    content = await _read_upload(file)

    def action(store):
        try:
            return make_json_safe(store.backoffice.bhavcopy.import_file(content, file.filename, exchange))
        except BhavcopyError as exc:
            raise HTTPException(status_code=422, detail=f"Bhavcopy not imported: {exc}") from exc
    return await run_in_threadpool(_with_store, action, "Bhavcopy import failed", True)


@app.post("/api/backoffice/broker-pnl")
async def broker_pnl_calibrate(file: UploadFile = File(...)):
    """Broker's daily "Realised & Unrealised" report (.XLS or .csv) for a day after the C/F:
    corrects the cost of the pre-C/F lots closed that day so realised matches the broker."""
    if not file.filename or not file.filename.lower().endswith((".xls", ".csv")):
        raise HTTPException(status_code=400, detail="Upload the broker P&L report (.XLS or .csv), e.g. MOP117_04-11-2026.XLS.")
    content = await _read_upload(file)

    def action(store):
        from .calibration import Calibrator
        try:
            return make_json_safe(Calibrator(store.backoffice).calibrate(content, file.filename))
        except OpeningPnlError as exc:
            raise HTTPException(status_code=422, detail=f"Broker P&L not applied: {exc}") from exc

    return await run_in_threadpool(_with_store, action, "Broker P&L calibration failed", True)


@app.get("/api/net-positions")
def net_positions_day(
    exchange: str = Query(..., min_length=3, max_length=3),
    trade_date: date = Query(...),
    search: str = Query("", max_length=100),
    sort: str = Query("line"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    """The daily net position rows of one exchange and day (every report column)."""
    exchange = _optional_exchange(exchange)
    if sort not in ROW_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(
        lambda store: make_json_safe(store.backoffice.closing_rates.rows(
            exchange, trade_date.isoformat(), search, sort, order, limit, skip)),
        "Unable to load net positions",
    )


@app.get("/api/net-positions/days")
def net_position_days():
    """Every imported day per exchange, newest first."""
    return _with_store(lambda store: store.backoffice.closing_rates.status(), "Unable to read net positions")


@app.post("/api/net-positions")
async def net_position_import(file: UploadFile = File(...)):
    return await closing_rates_import(file)


@app.get("/api/backoffice/closing-rates")
def closing_rates_status():
    return _with_store(lambda store: store.backoffice.closing_rates.status(), "Unable to read closing rates")


@app.post("/api/backoffice/closing-rates")
async def closing_rates_import(file: UploadFile = File(...)):
    """Import the broker's daily net position report (one day): the P&L input and its Close Rates."""
    if not file.filename or not file.filename.lower().endswith((".xls", ".xlsx", ".csv", ".txt", ".prn")):
        raise HTTPException(status_code=400, detail="Upload the broker's daily net position report (.xls, .xlsx, .csv or .txt).")
    content = await _read_upload(file)
    await run_in_threadpool(_check_broker_file, content)

    def action(store):
        try:
            result = store.backoffice.closing_rates.import_report(content, file.filename)
        except ClosingRateError as exc:
            raise HTTPException(status_code=422, detail=f"Net position not imported: {exc}") from exc
        # Closing rates for contracts not traded that day, and expiry settlements (best effort).
        try:
            result["bhavcopy"] = make_json_safe(store.backoffice.bhavcopy.fetch(result["date"]))
        except Exception as exc:  # pragma: no cover - network dependent
            result["bhavcopy"] = {"date": result["date"], "imported": [], "errors": {"ALL": str(exc)}}
        return result

    return await run_in_threadpool(_with_store, action, "Net position import failed", True)


@app.get("/api/backoffice/positions")
def backoffice_positions(
    filters: ReportFilters = Depends(report_filters),
    as_of: date | None = Query(None),
    sort: str = Query("unrealized_pnl"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=500),
    skip: int = Query(0, ge=0),
):
    """Open positions marked to LTP as of a date (default: 'To' date, else latest)."""
    if sort not in POSITION_SORT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Unsupported sort field: {sort}")
    return _with_store(
        lambda store: store.backoffice.position_rows(
            filters, as_of.isoformat() if as_of else None, sort, order, limit, skip),
        "Unable to load open positions",
    )


class LtpKey(BaseModel):
    exchange: str = Field(..., min_length=3, max_length=3)
    symbol: str = Field(..., min_length=1, max_length=100)
    expiry: str | None = Field(None, max_length=50)
    strike: float | int | None = None
    option_type: str | None = Field(None, max_length=10)
    date: date


class LtpUpdate(LtpKey):
    ltp: float = Field(..., ge=0)


def _ltp_args(body: LtpKey):
    strike = body.strike
    if isinstance(strike, float) and strike.is_integer():
        strike = int(strike)  # match how strikes are stored on net positions
    return (_optional_exchange(body.exchange), body.symbol, body.expiry, strike,
            body.option_type, body.date.isoformat())


@app.put("/api/backoffice/ltp")
def backoffice_set_ltp(body: LtpUpdate):
    """Store a manual LTP for one contract and date (overrides the Close Rate)."""
    args = _ltp_args(body)
    return _with_store(lambda store: store.backoffice.set_ltp(*args, body.ltp), "Unable to save LTP", True)


@app.delete("/api/backoffice/ltp")
def backoffice_clear_ltp(body: LtpKey):
    args = _ltp_args(body)
    return _with_store(lambda store: store.backoffice.clear_ltp(*args), "Unable to clear LTP", True)
