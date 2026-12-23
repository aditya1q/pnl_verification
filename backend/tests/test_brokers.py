"""Motilal / HKKR: the X-Broker header picks the broker's database; the comparison reads both."""

import unittest
import uuid

from fastapi.testclient import TestClient

from app import brokers
from app.auth import require_login
from app.database import MongoStore
from app.main import app


def position(day, symbol, strike, option_type, buy_qty, buy_value, close_rate, exchange="NSE"):
    return {"_id": f"{day}|{exchange}|{symbol}|03 NOV 2026|{strike}|{option_type}", "exchange": exchange,
            "symbol": symbol, "expiry": "03 NOV 2026", "expiry_date": "2026-11-03", "strike": strike,
            "option_type": option_type, "underlying": "NIFTY", "instrument_name": "OPTIDX", "trade_date": day,
            "buy_qty": buy_qty, "buy_value": buy_value, "sell_qty": 0, "sell_value": 0.0, "net_qty": buy_qty,
            "net_value": -buy_value, "close_rate": close_rate, "mtm": buy_qty * close_rate - buy_value}


class BrokerTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:10]
        self.saved = {k: dict(v) for k, v in brokers.BROKERS.items()}
        brokers.BROKERS["MOTILAL"]["database"] = f"broker_test_m_{suffix}"
        brokers.BROKERS["HKKR"]["database"] = f"broker_test_h_{suffix}"
        self.motilal = MongoStore(brokers.BROKERS["MOTILAL"]["database"])
        self.hkkr = MongoStore(brokers.BROKERS["HKKR"]["database"])
        try:
            self.motilal.ping()
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.tearDown()
            self.skipTest(f"MongoDB not available: {exc}")
        app.dependency_overrides[require_login] = lambda: None
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.pop(require_login, None)
        for store in (self.motilal, self.hkkr):
            store.client.drop_database(store.db.name)
            store.close()
        for key, value in self.saved.items():
            brokers.BROKERS[key].update(value)

    def test_header_picks_the_broker_database(self):
        self.motilal.db.net_positions.insert_one(position("2026-11-02", "NIFTY03NOVOPT", 23000, "CE", 75, 7500.0, 110))
        days = lambda headers: [d["date"] for d in self.client.get("/api/net-positions/days", headers=headers).json()]
        self.assertEqual(days({}), ["2026-11-02"])  # no header: Motilal
        self.assertEqual(days({"X-Broker": "motilal"}), ["2026-11-02"])
        self.assertEqual(days({"X-Broker": "HKKR"}), [])
        self.assertEqual(self.client.get("/api/net-positions/days", headers={"X-Broker": "XYZ"}).status_code, 400)

    def test_compare_net_positions(self):
        day = "2026-11-02"
        self.motilal.db.net_positions.insert_many([
            position(day, "NIFTY03NOVOPT", 23000, "CE", 75, 7500.0, 110),
            position(day, "NIFTY03NOVOPT", 23100, "CE", 75, 6000.0, 90),
            position(day, "NIFTY03NOVOPT", 23200, "PE", 150, 3000.0, 25)])
        self.hkkr.db.net_positions.insert_many([
            position(day, "NIFTY03NOVOPT", 23000, "CE", 75, 7500.0, 110),
            position(day, "NIFTY03NOVOPT", 23100, "CE", 150, 12000.0, 90),
            position(day, "NIFTY03NOVOPT", 23300, "PE", 75, 1500.0, 20)])
        result = self.client.get("/api/compare/net-positions", params={"exchange": "NSE", "trade_date": day}).json()
        self.assertEqual(result["counts"], {"MATCH": 1, "DIFFERENT": 1, "ONLY_MOTILAL": 1, "ONLY_HKKR": 1})
        different = next(r for r in result["rows"] if r["status"] == "DIFFERENT")
        self.assertEqual((different["strike"], different["differences"]["buy_qty"], different["differences"]["buy_value"]),
                         (23100, 75, 6000))
        self.assertEqual(result["totals"]["MOTILAL"]["buy_qty"], 300)
        self.assertEqual(result["totals"]["HKKR"]["buy_qty"], 300)
        days = self.client.get("/api/compare/days").json()
        self.assertEqual(days, [{"date": day, "exchange": "NSE", "brokers": ["MOTILAL", "HKKR"]}])


if __name__ == "__main__":
    unittest.main()
