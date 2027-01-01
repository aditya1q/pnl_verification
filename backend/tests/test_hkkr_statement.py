"""HKKR's Carry Forward: the "Arbitrager Statement" (.xlsx), one per exchange, read from the account's side."""

import io
import os
import unittest
import uuid

import openpyxl
from fastapi.testclient import TestClient

from app import brokers
from app.auth import require_login
from app.closing_rates import ClosingRateError, parse_report
from app.database import MongoStore
from app.hkkr import HkkrError, hkkr_layout, is_hkkr_statement, parse_hkkr_statement
from app.main import app
from app.mcx import LOT_SIZES, McxError, check_lot_sizes, parse_net_position

HEADER = (["Symbol", "Exchange", "Strike", "Option", "Expiry", "Buy", "Sale", "Net", "Buy", "Sale", "Net", "Avg",
           "Close", "Close", "Net Profit"],
          [" ", " ", "Price", "Type", "Date", "Qty", "Qty", "Qty", "Value", "Value", "Value", "Rate", "Price", "Value",
           "Loss"])
DOWNLOADS = os.path.join(os.path.expanduser("~"), "Downloads")


def statement(client, rows, lot=None, day="25-11-2026"):
    """Rows as (symbol, exchange, strike, option, expiry, printed net qty, avg, close); the other columns follow
    HKKR's arithmetic (lot: the MCX lot size, 1 for NSE / BSE)."""
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = "arbitrager"
    ws.append([None, None, "HKKR GLOBAL PRIVATE LIMITED"])
    ws.append([None, None, f"Arbitrager Statement From {day} To {day}"])
    ws.append(HEADER[0])
    ws.append(HEADER[1])
    ws.append(["**", f"Client :{client}         Fin.Balance  :   0.00"])
    sums = [0] * 10
    for symbol, exchange, strike, option, expiry, net, avg, close in rows:
        size = lot.get(symbol, 1) if lot else 1
        buy, sale = (net, 0) if net > 0 else (0, -net)
        buy_value, sale_value = buy * avg * size, sale * avg * size
        net_value, close_value = sale_value - buy_value, net * close
        pl = net_value + close_value * size
        values = [buy, sale, net, buy_value, sale_value, net_value, close_value, pl]
        ws.append([symbol, exchange, f"{strike:.4f}", option, expiry, buy, sale, net, buy_value, sale_value,
                   net_value, f"{avg:.4f}", f"{close:.4f}", close_value, pl])
        for i, v in enumerate(values):
            sums[i] += v
    ws.append(["**", "* Client Totals-x", None, None, None, *sums[:6], None, None, *sums[6:8]])
    ws.append([None, None, None, None, "Final Net After Exp.  :", 1.0])
    ws.append(["** Totals", None, None, None, None, *sums[:6], None, None, *sums[6:8]])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def nse_statement():
    # HKKR prints the account's long 5330 NIFTY futures as sold, and its short 13000 puts as bought.
    return statement("10412 MOFSL", [("NIFTY", "NFO", 0, "FF", "29-12-2026", -5330, 25504.7, 25937.0),
                                     ("NIFTY", "NFO", 23750, "PE", "01-12-2026", 13000, 6.15, 2.65)])


def mcx_statement():
    return statement("POMCX COMMODITY EXCHANGE (PO)",
                     [("ALUMINI", "MCXCO", 0, "FF", "31-12-2026", -5, 308.35, 300.35),
                      ("CRUDEOIL", "MCXCO", 6000, "PE", "16-12-2026", 18, 24.7, 18.7)],
                     lot={"ALUMINI": LOT_SIZES["ALUMINI"], "CRUDEOIL": LOT_SIZES["CRUDEOIL"]})


class ParseTests(unittest.TestCase):
    def test_statement_is_the_cf_of_the_previous_day_from_the_account_side(self):
        content = nse_statement()
        self.assertTrue(is_hkkr_statement(content))
        self.assertEqual(hkkr_layout(content), "STATEMENT")
        report = parse_hkkr_statement(content)
        self.assertEqual((report["statement_date"], report["as_of"], report["client"], report["exchanges"]),
                         ("2026-11-25", "2026-11-24", "10412 MOFSL", ["NSE"]))
        fut, put = report["rows"]
        self.assertEqual((fut["instrument_name"], fut["option_type"], fut["strike"], fut["expiry"]),
                         ("FUTIDX", "FX", 0, "29 DEC 2026"))
        self.assertEqual((fut["net_qty"], fut["buy_qty"], fut["sell_qty"]), (5330, 5330, 0))
        # Carried at the Avg Rate (the previous close); the statement day's close and MTM kept aside.
        self.assertEqual((float(fut["close_rate"]), float(fut["statement_close"])), (25504.7, 25937.0))
        self.assertAlmostEqual(float(fut["statement_pnl"]), 5330 * (25937.0 - 25504.7), places=2)
        self.assertEqual((put["option_type"], put["strike"], put["net_qty"], put["instrument_name"]),
                         ("PE", 23750, -13000, "OPTIDX"))

    def test_mcx_statement_rows_get_their_lot_size(self):
        report = parse_hkkr_statement(mcx_statement(), check_lot_sizes)
        alumini, crude = report["rows"]
        self.assertEqual((alumini["net_qty"], alumini["lot_size"], float(alumini["close_rate"])),
                         (5, LOT_SIZES["ALUMINI"], 308.35))
        self.assertEqual((crude["net_qty"], crude["instrument_name"], crude["strike"]), (-18, "OPTFUT", 6000))
        with self.assertRaisesRegex(HkkrError, "upload it as the MCX C/F"):
            parse_hkkr_statement(mcx_statement())

    def test_a_statement_with_the_days_trades_is_refused(self):
        book = openpyxl.load_workbook(io.BytesIO(nse_statement()))
        ws = book.active
        ws.cell(row=6, column=6).value = 10  # Buy 10 besides the Sale
        ws.cell(row=6, column=8).value = -5320
        ws.cell(row=6, column=9).value = 255047
        ws.cell(row=6, column=11).value = ws.cell(row=6, column=10).value - 255047
        buffer = io.BytesIO()
        book.save(buffer)
        with self.assertRaisesRegex(HkkrError, "includes the day's trades"):
            parse_hkkr_statement(buffer.getvalue())

    def test_rows_must_add_up_to_the_totals(self):
        book = openpyxl.load_workbook(io.BytesIO(nse_statement()))
        ws = book.active
        last = ws.max_row
        ws.cell(row=last, column=15).value = ws.cell(row=last, column=15).value + 100
        buffer = io.BytesIO()
        book.save(buffer)
        with self.assertRaisesRegex(HkkrError, "Totals mtm"):
            parse_hkkr_statement(buffer.getvalue())

    def test_statement_uploaded_as_a_days_net_position_is_explained(self):
        with self.assertRaisesRegex(ClosingRateError, "Upload C/F"):
            parse_report(nse_statement(), "10412_nse_25112026.xlsx")
        with self.assertRaisesRegex(McxError, "Upload C/F"):
            parse_net_position(mcx_statement(), "mcx carry 25112026.xlsx")


class RealStatementTests(unittest.TestCase):
    """The user's own 25-Nov statements, when present on this machine."""

    def load(self, name):
        path = os.path.join(DOWNLOADS, name)
        if not os.path.exists(path):
            self.skipTest(f"{path} not available")
        with open(path, "rb") as f:
            return f.read()

    def test_real_statements(self):
        for name, exchange, count in (("10412_nse_25112026.xlsx", "NSE", 84), ("10412_bse_25112026.xlsx", "BSE", 55),
                                      ("mcx carry 25112026.xlsx", "MCX", 289)):
            with self.subTest(name=name):
                report = parse_hkkr_statement(self.load(name), check_lot_sizes)
                self.assertEqual((report["as_of"], report["exchanges"], len(report["rows"])),
                                 ("2026-11-24", [exchange], count))
                self.assertTrue(all(r["net_qty"] for r in report["rows"]))


class UploadTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:10]
        self.saved = {k: dict(v) for k, v in brokers.BROKERS.items()}
        brokers.BROKERS["MOTILAL"]["database"] = f"hkkr_cf_test_m_{suffix}"
        brokers.BROKERS["HKKR"]["database"] = f"hkkr_cf_test_h_{suffix}"
        self.stores = [MongoStore(brokers.BROKERS[b]["database"]) for b in ("MOTILAL", "HKKR")]
        try:
            self.stores[0].ping()
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.tearDown()
            self.skipTest(f"MongoDB not available: {exc}")
        app.dependency_overrides[require_login] = lambda: None
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.pop(require_login, None)
        for store in self.stores:
            store.client.drop_database(store.db.name)
            store.close()
        for key, value in self.saved.items():
            brokers.BROKERS[key].update(value)

    def upload(self, broker, url, name, content):
        return self.client.post(url, headers={"X-Broker": broker}, files={"file": (name, content)})

    def test_nse_and_mcx_statements_become_the_hkkr_cf(self):
        result = self.upload("HKKR", "/api/backoffice/carry-forward", "10412_nse_25112026.xlsx", nse_statement())
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()["as_of"], result.json()["by_exchange"]), ("2026-11-24", {"NSE": 2}))
        cf = self.stores[1].db.carry_forward
        fut = cf.find_one({"option_type": "FX"})
        self.assertEqual((fut["qty"], fut["price"], fut["as_of"], fut["statement_close"]),
                         (5330, 25504.7, "2026-11-24", 25937.0))

        result = self.upload("HKKR", "/api/mcx/carry-forward", "mcx carry 25112026.xlsx", mcx_statement())
        self.assertEqual(result.status_code, 200, result.text)
        alumini = self.stores[1].db.mcx_carry_forward.find_one({"underlying": "ALUMINI"})
        self.assertEqual((alumini["qty"], alumini["multiplier"], alumini["price"], alumini["as_of"]),
                         (5, LOT_SIZES["ALUMINI"], 308.35, "2026-11-24"))
        self.assertEqual(self.stores[0].db.carry_forward.count_documents({}), 0)

    def test_cf_cost_lots_are_used_only_where_stored(self):
        self.upload("HKKR", "/api/mcx/carry-forward", "mcx carry 25112026.xlsx", mcx_statement())
        hkkr = self.stores[1]
        alumini = hkkr.db.mcx_carry_forward.find_one({"underlying": "ALUMINI"})
        crude = hkkr.db.mcx_carry_forward.find_one({"underlying": "CRUDEOIL"})
        costs = hkkr.mcx_cf_costs.collection
        # An R&U-style cost row (as Motilal's): one lot at cost, no FIFO lots.
        costs.insert_one({"_id": crude["_id"], "as_of": crude["as_of"], "qty": crude["qty"],
                          "multiplier": crude["multiplier"], "cost": 44000.0})
        lots = [[3000.0, 300.0], [2000.0, 310.0]]  # 5 lots of ALUMINI (1000 each) bought in two days
        costs.insert_one({"_id": alumini["_id"], "as_of": alumini["as_of"], "qty": alumini["qty"],
                          "multiplier": alumini["multiplier"], "cost": 1520000.0, "lots": lots})
        self.assertEqual(hkkr.mcx_cf_costs.lots(alumini["as_of"]), {alumini["_id"]: lots})
        self.assertEqual(set(hkkr.mcx_cf_costs.costs(alumini["as_of"])), {alumini["_id"], crude["_id"]})
        refused = self.client.post("/api/mcx/carry-forward/cost/from-motilal", headers={"X-Broker": "MOTILAL"})
        self.assertEqual(refused.status_code, 422)
        refused = self.client.post("/api/mcx/carry-forward/cost/from-motilal", headers={"X-Broker": "HKKR"})
        self.assertEqual(refused.status_code, 422)  # the (empty) Motilal test database has no MCX data
        self.assertIn("Motilal", refused.json()["detail"])

    def test_wrong_broker_or_file_is_refused(self):
        refused = self.upload("MOTILAL", "/api/backoffice/carry-forward", "10412_nse_25112026.xlsx", nse_statement())
        self.assertEqual(refused.status_code, 422)
        self.assertIn("Switch the broker", refused.json()["detail"])
        refused = self.upload("HKKR", "/api/backoffice/carry-forward", "NFO_NETPOSITION.txt", b"As On Date: 30/10/2026")
        self.assertEqual(refused.status_code, 422)
        refused = self.upload("HKKR", "/api/mcx/carry-forward", "10412_nse_25112026.xlsx", nse_statement())
        self.assertEqual(refused.status_code, 422)
        self.assertIn("NSE / BSE C/F", refused.json()["detail"])
        refused = self.upload("HKKR", "/api/backoffice/carry-forward", "mcx carry 25112026.xlsx", mcx_statement())
        self.assertEqual(refused.status_code, 422)
        self.assertIn("MCX C/F", refused.json()["detail"])
        self.assertEqual(self.stores[1].db.carry_forward.count_documents({}), 0)


if __name__ == "__main__":
    unittest.main()
