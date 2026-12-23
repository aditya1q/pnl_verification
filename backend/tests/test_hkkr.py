"""HKKR net position files: NSE / BSE and MCX layouts, read from the account's side (buy <-> sell flipped)."""

import io
import unittest
import uuid

import openpyxl
from fastapi.testclient import TestClient

from app import brokers
from app.auth import require_login
from app.closing_rates import ClosingRateError, parse_report
from app.database import MongoStore
from app.hkkr import hkkr_layout, is_hkkr_report
from app.main import app
from app.mcx import LOT_SIZES, McxError, parse_net_position

FO_HEADER = ["Instrument", "Exp.Date", "Strike Price", "Option", "Buy.Qty", "Buy Value", "Sell Qty", "Sell Value",
             "Net.Qty", "Net Value", "Avg.Rate", "Clos.Price", "Profit/Loss", "Net Qty in Units"]
MCX_HEADER = ["Instrument", "Exp.Date", "Buy.Qty", "Buy Value", "Sell Qty", "Sell Value", "Net.Qty", "Net Value",
              "Avg.Rate", "Clos.Price", "Profit/Loss", "Multi.", "User ID", "tender Start Date"]


def workbook(title, header, client, rows, totals, sheet="fonetpos"):
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = sheet
    ws.append([None, None, "HKKR GLOBAL PRIVATE LIMITED"])
    ws.append([None, None, f"{title} Date : From 01-12-2026 To 01-12-2026"])
    ws.append(header)
    ws.append(["**", f"Client : {client}"])
    for row in rows:
        ws.append(row)
    ws.append(totals)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def fo_file():
    # As HKKR prints them: the account bought 7800 NIFTY futures (HKKR shows them sold) and sold 65 of a PE
    # at 0.20 / bought 65 at 0.05 (HKKR: bought at 0.20, sold at 0.05).
    rows = [["FUTN-NIFTY", "29-12-2026", 0, None, 0, 0, 7800, 203324400.5, -7800, 203324400.5, 26067.23, 26090.9,
             -184619.5, -120],
            ["OPTN-NIFTY", "01-12-2026", 23500, "PE", 65, 13, 65, 3.25, 0, -9.75, 0, 25893.25, -9.75, None]]
    totals = ["**", "* Totals", None, None, 65, 13, 7865, 203324403.75, -7800, 203324390.75, None, None, -184629.25]
    return workbook("Client - Scrip Wise Net Position", FO_HEADER, "10412 MOFSL", rows, totals)


def mcx_file():
    lot = LOT_SIZES["CRUDEOIL"]
    rows = [["FUT-CRUDEOIL", "18-12-2026", 7, 5605600, 0, 0, 7, -5605600, 8008, 7982, -5605600 + 7 * 7982 * lot, 1,
             None, "14-12-2026"],
            ["OPT-CRUDEOIL-8500.00-CE", "16-12-2026", 0, 0, 5, 128910, -5, 128910, -257.82, 40, 128910 - 5 * 40 * lot,
             1, None, "14-12-2026"]]
    pl = sum(r[10] for r in rows)
    totals = ["**", "** Totals", None, 5605600, None, 128910, None, -5476690, None, None, pl]
    return workbook("Days Net Position", MCX_HEADER, "POMCX COMMODITY EXCHANGE (PO)", rows, totals, "conetpos")


class ParseTests(unittest.TestCase):
    def test_fo_layout_is_flipped_to_the_account_side(self):
        content = fo_file()
        self.assertTrue(is_hkkr_report(content))
        self.assertEqual(hkkr_layout(content), "FO")
        report = parse_report(content, "10412NSE.xlsx")
        self.assertEqual((report["as_of"], report["client"]), ("2026-12-01", "10412 MOFSL"))
        fut, option = report["rows"]
        self.assertEqual((fut["instrument_name"], fut["underlying"], fut["expiry"], fut["option_type"], fut["strike"]),
                         ("FUTIDX", "NIFTY", "29 DEC 2026", "FX", 0))
        self.assertEqual((fut["buy_qty"], float(fut["buy_value"]), fut["sell_qty"], float(fut["sell_value"])),
                         (7800, 203324400.5, 0, 0.0))
        self.assertEqual((fut["net_qty"], float(fut["net_value"]), float(fut["mtm"])), (7800, -203324400.5, 184619.5))
        self.assertEqual((option["option_type"], option["strike"], float(option["buy_value"]),
                          float(option["sell_value"]), float(option["net_value"])), ("PE", 23500, 3.25, 13.0, 9.75))
        self.assertEqual((report["totals"]["buy_qty"], report["totals"]["sell_qty"]), (7865, 65))

    def test_mcx_layout_is_flipped_and_avg_rate_positive(self):
        content = mcx_file()
        self.assertEqual(hkkr_layout(content), "MCX")
        report = parse_net_position(content, "01122026_MCX_NP.xlsx")
        fut, option = report["rows"]
        self.assertEqual((fut["underlying"], fut["option_type"], fut["instrument_name"]), ("CRUDEOIL", "FX", "FUTCOM"))
        self.assertEqual((fut["buy_qty"], fut["sell_qty"], float(fut["sell_value"]), fut["net_qty"]), (0, 7, 5605600, -7))
        self.assertEqual((option["option_type"], option["strike"], option["instrument_name"]), ("CE", 8500, "OPTFUT"))
        self.assertEqual((option["buy_qty"], float(option["buy_value"]), option["net_qty"]), (5, 128910, 5))
        self.assertEqual(float(option["avg_rate"]), 257.82)

    def test_wrong_exchange_is_refused(self):
        with self.assertRaisesRegex(McxError, "upload it under NSE / BSE"):
            parse_net_position(fo_file(), "10412NSE.xlsx")
        with self.assertRaisesRegex(ClosingRateError, "upload it under MCX"):
            parse_report(mcx_file(), "01122026_MCX_NP.xlsx")


class BrokerUploadTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:10]
        self.saved = {k: dict(v) for k, v in brokers.BROKERS.items()}
        brokers.BROKERS["MOTILAL"]["database"] = f"hkkr_test_m_{suffix}"
        brokers.BROKERS["HKKR"]["database"] = f"hkkr_test_h_{suffix}"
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

    def upload(self, broker, url="/api/net-positions", name="10412NSE.xlsx", content=None):
        return self.client.post(url, headers={"X-Broker": broker}, files={"file": (name, content or fo_file())})

    def test_hkkr_file_only_goes_to_hkkr(self):
        refused = self.upload("MOTILAL")
        self.assertEqual(refused.status_code, 422)
        self.assertIn("Switch the broker", refused.json()["detail"])
        motilal_file = b"not an hkkr file"
        self.assertIn("not an HKKR net position",
                      self.upload("HKKR", name="NETPOSS.csv", content=motilal_file).json()["detail"])
        self.assertEqual(self.stores[0].db.net_positions.count_documents({}), 0)

    def test_hkkr_upload_lands_in_the_hkkr_database(self):
        stored = self.upload("HKKR")
        self.assertEqual(stored.status_code, 200, stored.text)
        self.assertEqual(self.stores[1].db.net_positions.count_documents({"trade_date": "2026-12-01"}), 2)
        self.assertEqual(self.stores[0].db.net_positions.count_documents({}), 0)
        fut = self.stores[1].db.net_positions.find_one({"option_type": "FX"})
        self.assertEqual((fut["buy_qty"], fut["sell_qty"], fut["net_qty"]), (7800, 0, 7800))


if __name__ == "__main__":
    unittest.main()
