import atexit
import threading

from pymongo import ASCENDING, MongoClient

from .backoffice import Backoffice
from .mcx import (BHAV_CLOSE_COLLECTION, MCX_ENGINE_INDEXES, McxBackoffice, ensure_engine_indexes, McxCarryForwardStore, McxCfCostStore, McxDailyStore, McxDevolveStore,
                  McxRuCloseStore,
                  McxSettlementStore, rebuild_engine_inputs)
from .mcx_contracts import McxContractMaster
from .config import MONGODB_DATABASE, MONGODB_URI


_client = None
_client_lock = threading.Lock()
_indexed = set()  # databases whose indexes this process has already ensured


def shared_client():
    """The process-wide MongoClient (thread-safe, pooled): opening one per request costs a new connection
    pool and handshake every time."""
    global _client
    with _client_lock:
        if _client is None:
            _client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=2500)
            atexit.register(_client.close)
        return _client


class MongoStore:
    """MongoDB access: the Carry Forward, the daily net positions and prices."""

    def __init__(self, database=None, contracts_database=None):
        self.client = shared_client()
        self.db = self.client[database or MONGODB_DATABASE]
        # MCX lot sizes are exchange facts: one contract master (in the Motilal database) for every broker.
        self.contracts = McxContractMaster(self.client[contracts_database or MONGODB_DATABASE])
        self.backoffice = Backoffice(self.db)
        self.mcx = McxCarryForwardStore(self.db, self.contracts)
        self.mcx_daily = McxDailyStore(self.db, self.mcx, self.contracts)
        self.mcx_ru = McxRuCloseStore(self.db, self.mcx)
        self.mcx_settlements = McxSettlementStore(self.db, self.contracts)
        self.mcx_cf_costs = McxCfCostStore(self.db, self.mcx)
        self.mcx_devolve = McxDevolveStore(self.db)
        self.mcx_backoffice = McxBackoffice(self.db, self.mcx, self.mcx_settlements, self.mcx_cf_costs)

    def ping(self):
        self.client.admin.command("ping")

    def ensure_indexes_once(self):
        """Create the indexes the first time this process uses the database (no round trips afterwards)."""
        if self.db.name not in _indexed:
            self.indexes()
            _indexed.add(self.db.name)

    def indexes(self):
        prices = self.db["market_prices"]
        # One price per contract and day (same key and name as the index the Motilal database always had).
        prices.create_index([(f, ASCENDING) for f in ("exchange", "symbol", "expiry", "strike", "option_type", "date")],
                            unique=True, name="uq_market_price_contract_date")
        for name in MCX_ENGINE_INDEXES:
            ensure_engine_indexes(self.db[name], name)
        self.db[BHAV_CLOSE_COLLECTION].create_index([("symbol", ASCENDING), ("date", ASCENDING)],
                                                    name="ix_mcx_bhav_close_symbol_date")
        self.db["mcx_expiry_closeouts"].create_index([("trade_date", ASCENDING)], name="ix_mcx_closeout_date")
        self.backoffice.carry_forward.ensure_indexes()
        self.backoffice.closing_rates.ensure_indexes()
        self.backoffice.bhavcopy.ensure_indexes()
        self.mcx.ensure_indexes()
        self.mcx_daily.ensure_indexes()
        self.mcx_ru.ensure_indexes()
        self.mcx_settlements.ensure_indexes()
        self.mcx_cf_costs.ensure_indexes()
        self.mcx_devolve.ensure_indexes()

    def close(self):
        """Nothing to release: the client is shared by the whole process."""

    def rebuild_mcx(self):
        """Recompute the MCX engine inputs (day trades, Close Rates, expiry closes) after an MCX import."""
        self.contracts.load()
        self.mcx_daily._fill_pending_lots()
        return rebuild_engine_inputs(self.db, self.mcx, self.mcx_settlements)

    def mcx_futures_close(self, underlying, day):
        """The engine's close (broker first, then bhavcopy) of the underlying's nearest futures on ``day``."""
        fut = self.mcx_devolve._futures(underlying, day)
        doc = self.db["mcx_market_prices"].find_one({"date": day, "symbol": fut["symbol"], "expiry": fut["expiry"]},
                                                    sort=[("source", -1)])
        return doc["ltp"] if doc else None
