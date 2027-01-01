"""Regression tests for the January 2027 audit fixes (see AUDIT_REPORT.md): imports that never leave a day
or the MCX engine inputs empty, batched writes, the upload size limit and the lot-size table."""
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from app import main
from app.auth import require_login
from app.backoffice import ReportFilters
from app.database import MongoStore
from app.mcx import McxError, parse_mcx_bhavcopy
from app.mcx_contracts import LOT_SIZES, SEED_LOT_SIZES
from tests.test_carry_forward import report_text
from tests.test_mcx import GOLD, GOLD_BUYBACK, OPTION, PE_ROUND_TRIP, net_position, report

BHAV_HEAD = b"Date,Instrument Name,Symbol,Expiry Date,Option Type,Strike Price,Open,High,Low,Close\n"


class _Store(unittest.TestCase):
    def setUp(self):
        self.store = MongoStore(database=f"audit_test_{uuid.uuid4().hex[:10]}")
        try:
            self.store.ping()
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.skipTest(f"MongoDB not available: {exc}")
        self.store.indexes()

    def tearDown(self):
        self.store.client.drop_database(self.store.db.name)


class NetPositionImportTests(_Store):
    def _import(self, rows):
        return self.store.backoffice.closing_rates.import_report(report_text(rows, as_on="02/11/2026").encode(), "np.txt")

    def test_reimport_replaces_the_day_and_drops_rows_no_longer_reported(self):
        self._import([(23500, "CE", 10, 1000, 0, 0, 100), (23600, "CE", 0, 0, 5, 250, 50)])
        net, prices = self.store.backoffice.net, self.store.backoffice.market_prices
        self.assertEqual(net.count_documents({"trade_date": "2026-11-02"}), 2)
        self.assertEqual(prices.count_documents({"date": "2026-11-02", "source": "BROKER_CLOSE"}), 2)
        result = self._import([(23500, "CE", 12, 1320, 0, 0, 110)])
        self.assertEqual(result["contracts"], 1)
        rows = list(net.find({"trade_date": "2026-11-02"}))
        self.assertEqual([(r["strike"], r["buy_qty"], r["close_rate"]) for r in rows], [(23500, 12, 110.0)])
        price = prices.find_one({"date": "2026-11-02", "strike": 23500})
        self.assertEqual(price["ltp"], 110.0)
        self.assertEqual(prices.count_documents({"date": "2026-11-02", "strike": 23500}), 1)  # updated, not duplicated

    def test_failed_write_keeps_the_previous_day_rows(self):
        self._import([(23500, "CE", 10, 1000, 0, 0, 100)])
        with mock.patch.object(type(self.store.backoffice.net), "bulk_write", side_effect=RuntimeError("write failed")):
            with self.assertRaises(RuntimeError):
                self._import([(23600, "CE", 1, 100, 0, 0, 100)])
        rows = list(self.store.backoffice.net.find({"trade_date": "2026-11-02"}))
        self.assertEqual([r["strike"] for r in rows], [23500])  # the day is as it was, not empty


class McxRebuildTests(_Store):
    def _load(self):
        self.store.mcx.import_report(report([GOLD, OPTION]), "MCX_MOP117_30-10-2026.txt")
        self.store.mcx_daily.import_report(net_position("02-11-2026", [GOLD_BUYBACK, PE_ROUND_TRIP]), "x.txt")
        # Bhavcopy of 03-11: a close for a held contract (the PE) and for two the account never had.
        self.store.mcx_settlements.import_bhavcopy(
            BHAV_HEAD + b"03-Nov-2026,OPTFUT,CRUDEOIL,17NOV2026,PE,9000,0,0,0,150\n"
                        b"03-Nov-2026,OPTFUT,CRUDEOIL,17NOV2026,PE,8000,0,0,0,12\n"
                        b"03-Nov-2026,FUTCOM,NICKEL,30NOV2026,,0,0,0,0,1500\n", "mcx_03112026.csv")
        self.store.rebuild_mcx()

    def test_prices_only_for_held_contracts_and_pnl_uses_them(self):
        self._load()
        prices = self.store.db["mcx_market_prices"]
        self.assertEqual(prices.count_documents({"source": "BHAVCOPY"}), 1)
        self.assertEqual(prices.find_one({"source": "BHAVCOPY"})["strike"], 9000)
        self.assertEqual(self.store.db["mcx_bhav_closes"].count_documents({}), 3)  # the bhavcopy itself is kept whole
        self.assertIn("ix_mcx_price_symbol_strike_date", prices.index_information())
        self.assertIn("ix_mcx_trade_date", self.store.db["mcx_trades"].index_information())
        # The open PE (11,100 units, C/F at 155.4) is marked at the 03-11 bhavcopy close of 150.
        positions = self.store.mcx_backoffice.position_rows(ReportFilters(exchange="MCX"), "2026-11-03")["rows"]
        pe = next(r for r in positions if r["option_type"] == "PE")
        self.assertEqual((pe["ltp"], pe["ltp_source"]), (150.0, "BHAVCOPY"))

    def test_rebuild_is_repeatable_and_a_failure_keeps_the_old_inputs(self):
        self._load()
        trades, prices = self.store.db["mcx_trades"], self.store.db["mcx_market_prices"]
        before = (trades.count_documents({}), prices.count_documents({}))
        daily = self.store.mcx_backoffice.daily(ReportFilters(exchange="MCX"))
        self.store.rebuild_mcx()
        self.assertEqual((trades.count_documents({}), prices.count_documents({})), before)  # no rows doubled
        self.assertEqual(self.store.mcx_backoffice.daily(ReportFilters(exchange="MCX")), daily)
        with mock.patch("app.mcx._swap_engine_collections", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                self.store.rebuild_mcx()
        self.assertEqual((trades.count_documents({}), prices.count_documents({})), before)  # not emptied

    def test_bhavcopy_with_a_contract_twice_is_refused_before_anything_is_stored(self):
        twice = (BHAV_HEAD + b"03-Nov-2026,FUTCOM,GOLD,04DEC2026,,0,0,0,0,139000\n"
                             b"03-Nov-2026,FUTCOM,GOLD,04DEC2026,,0,0,0,0,139100\n")
        with self.assertRaisesRegex(McxError, "twice"):
            parse_mcx_bhavcopy(twice, "mcx_03112026.csv")
        with self.assertRaises(McxError):
            self.store.mcx_settlements.import_bhavcopy(twice, "mcx_03112026.csv")
        self.assertEqual(self.store.db["mcx_bhav_closes"].count_documents({}), 0)


class LotSizeTableTests(_Store):
    def test_reload_never_empties_the_table_and_drops_removed_lot_sizes(self):
        contracts = self.store.contracts
        contracts.collection.insert_one({"_id": "NEWMETAL", "lot_size": 0.5})
        contracts.load()
        self.assertEqual(float(LOT_SIZES["NEWMETAL"]), 0.5)
        contracts.collection.delete_one({"_id": "NEWMETAL"})
        with mock.patch.dict(LOT_SIZES):  # restores the shared table afterwards
            contracts.load()
            self.assertNotIn("NEWMETAL", LOT_SIZES)
            self.assertEqual(LOT_SIZES["GOLD"], SEED_LOT_SIZES["GOLD"])


class UploadApiTests(unittest.TestCase):
    def setUp(self):
        main.app.dependency_overrides[require_login] = lambda: None
        self.client = TestClient(main.app)

    def tearDown(self):
        main.app.dependency_overrides.pop(require_login, None)

    def test_file_over_the_size_limit_is_refused(self):
        with mock.patch.object(main, "MAX_UPLOAD_BYTES", 1024):
            response = self.client.post("/api/net-positions", files={"file": ("big.txt", b"x" * 5000)})
        self.assertEqual(response.status_code, 413)
        self.assertIn("larger than", response.json()["detail"])

    def test_unreadable_file_is_a_clear_422_not_a_server_error(self):
        response = self.client.post("/api/net-positions", files={"file": ("junk.txt", b"not a report\n")})
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
