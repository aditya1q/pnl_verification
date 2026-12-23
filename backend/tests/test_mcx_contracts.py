"""MCX contract master: lot sizes of new commodities learned from the files, or set by hand."""
import unittest
import uuid
from decimal import Decimal
from pathlib import Path

from app.database import MongoStore
from app.mcx import McxError, parse_mcx_bhavcopy, parse_net_position
from app.mcx_contracts import LOT_SIZES, SEED_LOT_SIZES, lot_from_bhavcopy, lot_from_rows
from test_mcx import GOLD, LOTS, OPTION, net_position, report

NETPOS_21 = Path(r"C:/Users/aditya/Downloads/B-117_21122026/NETPOSS21122026_MCX_B-117.txt")
# A made-up commodity (not in the seed): the tests do not depend on any real contract's lot size.
NEW_OPEN = ("TESTGAS", "FF", 0, "29-01-2027", 2, 150000.0, 0, 0.0, 310.0)    # 2 lots long, lot 250
NEW_FLAT = ("TESTGAS", "FF", 0, "29-01-2027", 1, 75000.0, 1, 76000.0, 305.0)  # squared off the same day


def _reset_lot_sizes():
    LOT_SIZES.clear()
    LOT_SIZES.update(SEED_LOT_SIZES)


class LotMathTests(unittest.TestCase):
    def test_lot_from_rows(self):
        # ELECDMBL on 21-12-2026: Net Qty 1, ClosRate 6052, MTM 1600, Net Value -301000 -> 50.
        self.assertEqual(lot_from_rows([(1, Decimal("6052"), Decimal("302600")),
                                        (-1, Decimal("6339"), Decimal("-316950"))]), 50)
        self.assertIsNone(lot_from_rows([(0, Decimal("6052"), Decimal("0"))]))  # nothing open: nothing proved
        self.assertIsNone(lot_from_rows([(1, Decimal("100"), Decimal("5000")), (1, Decimal("100"), Decimal("6000"))]))
        self.assertEqual(lot_from_rows([(3, Decimal("2000"), Decimal("750"))]), Decimal("0.125"))

    def test_lot_from_bhavcopy(self):
        self.assertEqual(lot_from_bhavcopy([(49.79, 50.58), (49.9, 50.2)]), 50)
        self.assertIsNone(lot_from_bhavcopy([(98.8, 101.9)]))  # 99, 100 and 101 all fit: not decided


class ParseTests(unittest.TestCase):
    def tearDown(self):
        _reset_lot_sizes()

    def test_new_commodity_is_learned_from_its_open_rows(self):
        LOTS["TESTGAS"] = 250
        try:
            parsed = parse_net_position(net_position("02-11-2026", [NEW_OPEN]), "x.txt")
        finally:
            del LOTS["TESTGAS"]
        self.assertEqual(parsed["learned_lot_sizes"], {"TESTGAS": 250})
        self.assertEqual(parsed["rows"][0]["lot_size"], 250)

    def test_new_commodity_only_squared_off_is_imported_without_a_lot_size(self):
        LOTS["TESTGAS"] = 250
        try:
            parsed = parse_net_position(net_position("02-11-2026", [NEW_FLAT]), "x.txt")
        finally:
            del LOTS["TESTGAS"]
        self.assertEqual((parsed["learned_lot_sizes"], parsed["pending_lot_sizes"]), ({}, ["TESTGAS"]))
        self.assertIsNone(parsed["rows"][0]["lot_size"])

    def test_known_lot_size_contradicted_by_the_file_is_refused(self):
        LOTS["TESTGAS"] = 250
        LOT_SIZES["TESTGAS"] = 100
        try:
            with self.assertRaisesRegex(McxError, r"does not match lot size 100 \(the file shows 250\).*Lot sizes"):
                parse_net_position(net_position("02-11-2026", [NEW_OPEN]), "x.txt")
        finally:
            del LOTS["TESTGAS"]

    def test_bhavcopy_gives_lot_bounds(self):
        header = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
                  "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
                  "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks")
        row = ("2026-11-03,2026-11-03,CO,MCX,COF,1,,TESTGAS,,2026-11-27,2026-11-27,0.00,,,300,310,300,305,,300,0,305,"
               "0,,4,305000.00,4,1,1,")  # 4 lots for 305000 rupees, traded 300-310: 245.97 <= lot <= 254.17
        parsed = parse_mcx_bhavcopy(f"{header}\n{row}\n".encode(), "Bhavcopy_MCX_CO_0_0_0_20261103_F_0000.csv")
        (low, high), = parsed["lot_bounds"]["TESTGAS"]
        self.assertAlmostEqual(low, 305000 / (4 * 310))
        self.assertAlmostEqual(high, 305000 / (4 * 300))

    @unittest.skipUnless(NETPOS_21.exists(), "broker MCX net position of 21-12-2026 not present")
    def test_real_file_with_elecdmbl(self):
        parsed = parse_net_position(NETPOS_21.read_bytes(), NETPOS_21.name)
        elec = [r for r in parsed["rows"] if r["underlying"] == "ELECDMBL"]
        self.assertEqual(len(elec), 2)
        self.assertTrue(all(r["lot_size"] == 50 for r in elec))
        for r in parsed["rows"]:  # every row: MTM = Net Value + Net Qty x ClosRate x lot size
            self.assertLessEqual(abs(r["net_value"] + r["net_qty"] * r["close_rate"] * r["lot_size"] - r["mtm"]),
                                 max(Decimal("0.05"), abs(r["net_qty"]) * r["lot_size"] * Decimal("0.005")))


class StoreTests(unittest.TestCase):
    def setUp(self):
        name = f"mcx_lots_{uuid.uuid4().hex[:10]}"
        self.store = MongoStore(database=name, contracts_database=name)
        try:
            self.store.ping()
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.store.close()
            self.skipTest(f"MongoDB not available: {exc}")
        self.store.indexes()
        self.store.mcx.import_report(report([GOLD, OPTION]), "MCX_MOP117_30-10-2026.txt")
        LOTS["TESTGAS"] = 250

    def tearDown(self):
        del LOTS["TESTGAS"]
        _reset_lot_sizes()
        self.store.client.drop_database(self.store.db.name)
        self.store.close()

    def test_learned_lot_size_is_stored_and_checks_the_next_file(self):
        first = self.store.mcx_daily.import_report(net_position("02-11-2026", [NEW_OPEN]), "x.txt")
        self.assertEqual(first["new_lot_sizes"], {"TESTGAS": 250})
        stored = {r["underlying"]: r for r in self.store.contracts.rows()}["TESTGAS"]
        self.assertEqual((stored["lot_size"], stored["source"]), (250, "NET_POSITION"))
        self.store.rebuild_mcx()
        trade = self.store.db["mcx_trades"].find_one({"underlying": "TESTGAS"})
        self.assertEqual((trade["buy_qty"], trade["buy_value"]), (500, 150000))  # 2 lots x 250
        LOTS["TESTGAS"] = 100  # a file printed with another lot size is refused, not re-learned
        with self.assertRaisesRegex(McxError, "does not match lot size 250"):
            self.store.mcx_daily.import_report(net_position("03-11-2026", [NEW_OPEN]), "x.txt")

    def test_squared_off_rows_take_the_lot_size_once_set(self):
        result = self.store.mcx_daily.import_report(net_position("02-11-2026", [NEW_FLAT]), "x.txt")
        self.assertEqual((result["new_lot_sizes"], result["lot_size_pending"]), ({}, ["TESTGAS"]))
        self.assertIsNone(self.store.mcx_daily.collection.find_one({"underlying": "TESTGAS"})["lot_size"])
        self.store.contracts.set("testgas", 250, "MCX circular")
        self.store.rebuild_mcx()
        self.assertEqual(self.store.mcx_daily.collection.find_one({"underlying": "TESTGAS"})["lot_size"], 250)
        trade = self.store.db["mcx_trades"].find_one({"underlying": "TESTGAS"})
        self.assertEqual((trade["buy_qty"], trade["sell_qty"]), (250, 250))
        pnl = self.store.mcx_backoffice.daily(_filters(), "date", "asc", 10, 0)
        day = next(r for r in pnl["rows"] if r["date"] == "2026-11-02")
        # GOLD and the option are not traded that day; TESTGAS squared off: 76000 - 75000 realised.
        self.assertAlmostEqual(day["realized_pnl"], 1000, places=2)

    def test_hand_set_lot_size_overrides_and_can_be_removed(self):
        self.store.contracts.set("GOLD", 1000)
        self.assertEqual(LOT_SIZES["GOLD"], 1000)
        self.store.contracts.set("GOLD", 0)
        self.assertEqual(LOT_SIZES["GOLD"], 100)  # back to the seed
        with self.assertRaises(ValueError):
            self.store.contracts.set("GOLD", -5)


def _filters():
    from app.backoffice import ReportFilters
    return ReportFilters(exchange="MCX")
