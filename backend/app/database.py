from pymongo import MongoClient

from .backoffice import Backoffice
from .mcx import (McxBackoffice, McxCarryForwardStore, McxCfCostStore, McxDailyStore, McxDevolveStore,
                  McxRuCloseStore,
                  McxSettlementStore, rebuild_engine_inputs)
from .config import MONGODB_DATABASE, MONGODB_URI


class MongoStore:
    """MongoDB access: the Carry Forward, the daily net positions and prices."""

    def __init__(self, database=None):
        self.client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=2500)
        self.db = self.client[database or MONGODB_DATABASE]
        self.backoffice = Backoffice(self.db)
        self.mcx = McxCarryForwardStore(self.db)
        self.mcx_daily = McxDailyStore(self.db, self.mcx)
        self.mcx_ru = McxRuCloseStore(self.db, self.mcx)
        self.mcx_settlements = McxSettlementStore(self.db)
        self.mcx_cf_costs = McxCfCostStore(self.db, self.mcx)
        self.mcx_devolve = McxDevolveStore(self.db)
        self.mcx_backoffice = McxBackoffice(self.db, self.mcx, self.mcx_settlements, self.mcx_cf_costs)

    def ping(self):
        self.client.admin.command("ping")

    def indexes(self):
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
        self.client.close()

    def rebuild_mcx(self):
        """Recompute the MCX engine inputs (day trades, Close Rates, expiry closes) after an MCX import."""
        return rebuild_engine_inputs(self.db, self.mcx, self.mcx_settlements)

    def mcx_futures_close(self, underlying, day):
        """The engine's close (broker first, then bhavcopy) of the underlying's nearest futures on ``day``."""
        fut = self.mcx_devolve._futures(underlying, day)
        doc = self.db["mcx_market_prices"].find_one({"date": day, "symbol": fut["symbol"], "expiry": fut["expiry"]},
                                                    sort=[("source", -1)])
        return doc["ltp"] if doc else None
