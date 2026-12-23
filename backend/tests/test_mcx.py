"""MCX Carry Forward: the broker's MCX Realised & Unrealised report of the C/F date."""
import unittest
import uuid
from pathlib import Path

from app.database import MongoStore
from app.mcx import RU_COLLECTION, McxError, parse_report, to_positions

XLS = Path(__file__).resolve().parents[1] / "data" / "mcx" / "MCX_MOP117_30-10-2026.XLS"
HEADER = ["Client Code", "Security Name", "Option Type", "Strike Price", "Realised Qty", "Realised Buy Value",
          "Realised Sell Value", "Realised P&L", "Unrealised Qty", "Unrealised Buy Value", "Unrealised Sell Value",
          "Unrealised Value", "Close Rate", "Close Value", "Unrealised With Closing P&L", "Unrealised P&L",
          "Realised+Unrealised", "MTM"]


def report(rows, title=True, totals=None):
    """Tab-separated report. rows: (security, opt, strike, real_qty, real_buy, real_sell, qty, u_buy, u_sell, close, close_value)."""
    lines = []
    if title:
        lines += ["MCX Realised & Unrealised - Client: 30-10-2026-30-10-2026 ( )",
                  "MCX Realised & Unrealised - Client: MOP117 (NCR1 )"]
    lines.append("\t".join(HEADER))
    sums = [0.0] * 6
    for sec, opt, strike, rq, rb, rs, q, ub, us, close, cv in rows:
        lines.append("\t".join(str(v) for v in ["MOP117", sec, opt, f"{strike:,.2f}", f"{rq:,.2f}", f"{rb:,.2f}",
                                                 f"{rs:,.2f}", f"{rs - rb:,.2f}", f"{q:,.2f}", f"{ub:,.2f}", f"{us:,.2f}",
                                                 f"{us - ub:,.2f}", f"{close:,.2f}", f"{cv:,.2f}", "0", "0", "0", "0"]))
        sums = [a + b for a, b in zip(sums, [rq, rb, rs, q, ub, us])]
    rq, rb, rs, q, ub, us = totals or sums
    lines.append("\t".join(["TOTALS", "", "", "", f"{rq:,.2f}", f"{rb:,.2f}", f"{rs:,.2f}", "0", f"{q:,.2f}",
                            f"{ub:,.2f}", f"{us:,.2f}", "0"]))
    return ("\n".join(lines) + "\n").encode()


GOLD = ("FUTCOMGOLD04DEC2026", "FF", 0, 20, 278530000, 284695125, -3, 0, 41834475, 138485, -41545500)
SILVER100 = ("FUTCOMSILVER10026FEB2027", "FF", 0, 0, 0, 0, -60700, 0, 11877675.74, 1872, -11363040)
OPTION = ("OPTFUTCRUDEOIL17NOV2026", "PE", 9000, 0, 0, 0, 11100, 1847276.29, 0, 155.4, 1724940)
CLOSED = ("FUTCOMCRUDEOIL19NOV2026", "FF", 0, 100, 959933.33, 988800, 0, 0, 0, 9937, 0)


class ParseTests(unittest.TestCase):
    def test_tab_separated_report(self):
        parsed = parse_report(report([GOLD, SILVER100, OPTION, CLOSED]), "MCX_MOP117_30-10-2026.txt")
        self.assertEqual((parsed["as_of"], parsed["client"], len(parsed["rows"])), ("2026-10-30", "MOP117 / NCR1", 4))
        positions = {p["underlying"]: p for p in to_positions(parsed)}
        self.assertEqual(set(positions), {"GOLD", "SILVER100", "CRUDEOIL"})  # the closed contract is not carried
        gold = positions["GOLD"]
        self.assertEqual((gold["qty"], gold["price"], gold["multiplier"], gold["value"]), (-3, 138485, 100, 41545500))
        self.assertEqual(positions["SILVER100"]["expiry"], "26 FEB 2027")
        self.assertEqual((positions["CRUDEOIL"]["option_type"], positions["CRUDEOIL"]["strike"]), ("PE", 9000))

    def test_date_from_file_name_without_title(self):
        parsed = parse_report(report([GOLD], title=False), "MCX_MOP117_30-10-2026.txt")
        self.assertEqual(parsed["as_of"], "2026-10-30")
        with self.assertRaisesRegex(McxError, "report date not found"):
            parse_report(report([GOLD], title=False), "MCX-net-position.txt")

    def test_chosen_date_for_file_without_date(self):
        parsed = parse_report(report([GOLD], title=False), "MCX-net-position.txt", "2026-10-30")
        self.assertEqual((parsed["as_of"], parsed["date_from"]), ("2026-10-30", "2026-10-30"))
        with self.assertRaisesRegex(McxError, "the file is for 2026-10-30, but 2026-11-13 was chosen"):
            parse_report(report([GOLD]), "MCX_MOP117_30-10-2026.txt", "2026-11-13")

    def test_totals_must_match(self):
        with self.assertRaisesRegex(McxError, "do not add up"):
            parse_report(report([GOLD], totals=[20, 278530000, 284695125, -4, 0, 41834475]), "x.txt")

    def test_wrong_multiplier_is_refused(self):
        wrong = GOLD[:-1] + (-415455,)  # Close Value as if GOLD were price x qty
        with self.assertRaisesRegex(McxError, "multiplier for GOLD"):
            parse_report(report([wrong]), "x.txt")

    def test_new_commodity_takes_the_multiplier_its_rows_prove(self):
        # ELECDMBL is not in MULTIPLIERS: Close Value / (Unrealised Qty x Close Rate) = 50 on both rows.
        dec = ("FUTCOMELECDMBL30DEC2026", "FF", 0, 0, 0, 0, 1, 301000, 0, 6052, 302600)
        jan = ("FUTCOMELECDMBL29JAN2027", "FF", 0, 0, 0, 0, -2, 0, 627100, 6339, -633900)
        parsed = parse_report(report([dec, jan]), "x.txt")
        self.assertEqual(parsed["multipliers"], {"ELECDMBL": 50})
        self.assertEqual({p["expiry"]: p["multiplier"] for p in to_positions(parsed)},
                         {"30 DEC 2026": 50, "29 JAN 2027": 50})
        bad = jan[:-1] + (-63390,)  # rows that disagree: the report cannot be checked
        with self.assertRaisesRegex(McxError, "new MCX commodity ELECDMBL"):
            parse_report(report([dec, bad]), "x.txt")

    def test_duplicate_contract_is_refused(self):
        with self.assertRaisesRegex(McxError, "duplicate contract"):
            parse_report(report([GOLD, GOLD]), "x.txt")

    def test_csv_xlsx_and_csv_saved_as_xls_read_the_same(self):
        import csv as csv_module, io, openpyxl
        rows = [line.split("	") for line in report([GOLD, SILVER100, OPTION, CLOSED]).decode().splitlines()]
        text = io.StringIO()
        csv_module.writer(text).writerows(rows)  # commas inside numbers get quoted, as Excel does
        book = openpyxl.Workbook()
        for row in rows:  # numbers as real numbers, as in a sheet typed or saved in Excel
            book.active.append([float(v.replace(",", "")) if v.replace(",", "").replace(".", "", 1).lstrip("-").isdigit() else v for v in row])
        xlsx = io.BytesIO()
        book.save(xlsx)
        expected = parse_report(report([GOLD, SILVER100, OPTION, CLOSED]), "MCX_MOP117_30-10-2026.txt")
        for content, name in [(text.getvalue().encode(), "MCX_MOP117_30-10-2026.csv"),
                              (text.getvalue().encode(), "MCX_MOP117_30-10-2026.XLS"),
                              (xlsx.getvalue(), "MCX_MOP117_30-10-2026.xlsx")]:
            self.assertEqual(parse_report(content, name), expected, name)

    def test_html_saved_as_xls_is_refused(self):
        with self.assertRaisesRegex(McxError, "web page"):
            parse_report(b"<html><table><tr><td>x</td></tr></table></html>", "report.xls")

    @unittest.skipUnless(XLS.exists(), "broker MCX .xls sample not present")
    def test_udiff_bhavcopy_uses_close_price(self):
        from app.mcx import parse_mcx_bhavcopy
        head = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
                "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
                "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,"
                "Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4\n")
        body = ("2026-11-02,2026-11-02,CO,MCX,FUO,1,,GOLDM,,2026-11-27,2026-11-27,126500.00,PE,,0,0,0,65.00,,"
                "60,0,42.50,0,,0,0.00,0,1,1,,,,,\n"
                "2026-11-02,2026-11-02,CO,MCX,COF,2,,GOLD,,2026-12-04,2026-12-04,0.00,,,1,1,1,139100.00,,"
                "1,0,139100.00,0,,0,0.00,0,1,1,,,,,\n")
        parsed = parse_mcx_bhavcopy((head + body).encode(), "Bhavcopy_MCX_CO_0_0_0_20261102_F_0000.csv")
        self.assertEqual(parsed["date"], "2026-11-02")
        option, future = parsed["closes"]
        self.assertEqual((option["underlying"], option["instrument_name"], option["option_type"], option["close"]),
                         ("GOLDM", "OPTFUT", "PE", 65.0))
        self.assertEqual((future["instrument_name"], future["option_type"], future["close"]), ("FUTCOM", "FX", 139100.0))

    def test_real_report(self):
        parsed = parse_report(XLS.read_bytes(), XLS.name)
        positions = to_positions(parsed)
        self.assertEqual((parsed["as_of"], len(parsed["rows"]), len(positions)), ("2026-10-30", 378, 277))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = MongoStore(database=f"mcx_test_{uuid.uuid4().hex[:10]}")
        try:
            self.store.ping()
        except Exception as exc:  # pragma: no cover - depends on the machine
            self.store.close()
            self.skipTest(f"MongoDB not available: {exc}")
        self.store.indexes()

    def tearDown(self):
        self.store.client.drop_database(self.store.db.name)
        self.store.close()

    def test_import_replaces_and_leaves_nse_bse_alone(self):
        nse = {"_id": "NSE|NIFTY03NOVOPT|03 NOV 2026|25000|CE", "exchange": "NSE", "as_of": "2026-10-30", "qty": 75}
        self.store.backoffice.carry_forward.collection.insert_one(nse)
        first = self.store.mcx.import_report(report([GOLD, SILVER100, OPTION]), "MCX_MOP117_30-10-2026.txt")
        self.assertEqual((first["open_positions"], first["futures"], first["options"]), (3, 2, 1))
        again = self.store.mcx.import_report(report([GOLD]), "MCX_MOP117_30-10-2026.txt")
        self.assertEqual(again["open_positions"], 1)
        self.assertEqual(self.store.mcx.collection.count_documents({}), 1)
        self.assertEqual(list(self.store.backoffice.carry_forward.collection.find()), [nse])
        self.assertEqual(self.store.backoffice.carry_forward.cutoffs(), {"NSE": "2026-10-30"})
        status = self.store.mcx.status()
        self.assertEqual((status[0]["exchange"], status[0]["as_of"], status[0]["positions"]), ("MCX", "2026-10-30", 1))
        rows = self.store.mcx.rows("gold")
        self.assertEqual((rows["total"], rows["totals"]["value"]), (1, 41545500))


NETPOS_25 = Path(r"C:/Users/aditya/Downloads/B-117_25112026/B-117_25112026/NETPOSS25112026_MCX_B-117.txt")
LOTS = {"GOLD": 100, "CRUDEOIL": 100, "SILVER100": 10}


def net_position(day, rows, total_mtm=None):
    """MCX Clientwise Net Position text for ``day`` (dd-mm-yyyy).
    rows: (symbol, OPTYPE, strike, expiry dd-mm-yyyy, buy_qty, buy_value, sale_qty, sale_value, close)."""
    lines = ["                 Clientwise Net Position                           Print Date : 26/11/2026",
             f"             From : {day} To :{day}",
             f"  MOTILAL OSWAL FINANCIAL SERVICES LIMITED(BRANCH)          Closing Rate Date: {day}",
             "                 Exchange :     MCX                User ID : ", "",
             "Exch   Symbol        OPTYPE STK    Expiry Date   Buy Qty         Buy Value     Sale Qty          Sale Value"
             "   Net Qty         Net Value    AvgRate   ClosRate               MTM   Org.Client",
             " MOP117      NCR1                                         Total Margin : ", ""]
    sums = [0, 0.0, 0, 0.0, 0, 0.0, 0.0]
    for sym, opt, strike, expiry, bq, bv, sq, sv, close in rows:
        nq, nv = bq - sq, sv - bv
        mtm = nv + nq * close * LOTS[sym]
        avg = abs(nv / (nq * LOTS[sym])) if nq else 0
        lines.append(f"MCX    {sym:<14} {opt}  {strike:9.2f} {expiry} {bq:9d} {bv:18.2f} {sq:11d} {sv:19.2f} {nq:9d} "
                     f"{nv:17.2f} {avg:10.2f} {close:10.2f} {mtm:17.2f}")
        sums = [a + b for a, b in zip(sums, [bq, bv, sq, sv, nq, nv, mtm])]
    if total_mtm is not None:
        sums[6] = total_mtm
    bq, bv, sq, sv, nq, nv, mtm = sums
    lines += ["", f"  Client Total        {bq} {bv:.2f} {sq} {sv:.2f} {nq} {nv:.2f}       {mtm:.2f}",
              "        Brok:    0.00 Stax:   0.00  Stampduty:      28.62",
              "        Turnover          2862075.00 Exposure :  13033.00 Ctt Amt   0.00      Net Amount :     -38.76"]
    return ("\n".join(lines) + "\n").encode()


GOLD_BUYBACK = ("GOLD", "FF", 0, "04-12-2026", 3, 41700000.0, 0, 0.0, 139000.0)  # buys back the C/F short 3 lots
PE_ROUND_TRIP = ("CRUDEOIL", "PE", 9000, "17-11-2026", 1, 16000.0, 1, 16000.0, 160.0)


class DailyTests(StoreTests):
    def test_parse_checks_rows_totals_and_lot_sizes(self):
        from app.mcx import parse_net_position
        parsed = parse_net_position(net_position("02-11-2026", [GOLD_BUYBACK, PE_ROUND_TRIP]), "x.txt")
        self.assertEqual((parsed["as_of"], parsed["client"], len(parsed["rows"])), ("2026-11-02", "MOP117 / NCR1", 2))
        gold = parsed["rows"][0]
        self.assertEqual((gold["expiry"], gold["option_type"], gold["strike"], gold["instrument_name"]),
                         ("04 DEC 2026", "FX", 0, "FUTCOM"))
        self.assertEqual(parsed["charges"]["stamp_duty"], 28.62)
        with self.assertRaisesRegex(McxError, "Client Total mtm"):
            parse_net_position(net_position("02-11-2026", [GOLD_BUYBACK], total_mtm=1), "x.txt")
        bad = net_position("02-11-2026", [GOLD_BUYBACK]).decode().replace("139000.00", "13900.00").encode()  # ClosRate (and AvgRate)
        with self.assertRaisesRegex(McxError, "lot size"):
            parse_net_position(bad, "x.txt")
        ranged = net_position("02-11-2026", [GOLD_BUYBACK]).replace(b"To :02-11-2026", b"To :03-11-2026")
        with self.assertRaisesRegex(McxError, "single-day report"):
            parse_net_position(ranged, "x.txt")
        with self.assertRaisesRegex(McxError, "Realised & Unrealised report"):
            parse_net_position(report([GOLD]), "MCX_MOP117_30-10-2026.txt")

    @unittest.skipUnless(NETPOS_25.exists(), "broker MCX net position sample not present")
    def test_real_net_position(self):
        from app.mcx import parse_net_position
        parsed = parse_net_position(NETPOS_25.read_bytes(), NETPOS_25.name)
        self.assertEqual((parsed["as_of"], len(parsed["rows"]), float(parsed["totals"]["mtm"])), ("2026-11-25", 334, -9884))

    def test_import_order_and_missing_days(self):
        with self.assertRaisesRegex(McxError, "Carry Forward first"):
            self.store.mcx_daily.import_report(net_position("02-11-2026", [GOLD_BUYBACK]), "x.txt")
        self.store.mcx.import_report(report([GOLD, OPTION]), "MCX_MOP117_30-10-2026.txt")
        with self.assertRaisesRegex(McxError, "on or before the MCX C/F date"):
            self.store.mcx_daily.import_report(net_position("30-10-2026", [GOLD_BUYBACK]), "x.txt")
        first = self.store.mcx_daily.import_report(net_position("02-11-2026", [GOLD_BUYBACK]), "x.txt")
        self.assertEqual((first["previous"], first["missing_days"], first["open_positions"]), ("2026-10-30", [], 1))
        third = self.store.mcx_daily.import_report(net_position("04-11-2026", [PE_ROUND_TRIP]), "x.txt")
        self.assertEqual(third["missing_days"], ["2026-11-03"])
        self.store.mcx_daily.import_report(net_position("04-11-2026", [PE_ROUND_TRIP]), "x.txt")
        self.assertEqual(self.store.mcx_daily.collection.count_documents({}), 2)  # re-import replaces the day
        rows = self.store.mcx_daily.rows("2026-11-04")
        self.assertEqual((rows["total"], rows["totals"]["buy_value"], rows["rows"][0]["report_exchange"]), (1, 16000, "MCX"))
        self.assertEqual([d["date"] for d in self.store.mcx_daily.days()], ["2026-11-04", "2026-11-02"])


class EngineTests(StoreTests):
    """MCX through the NSE / BSE Backoffice engine."""

    def test_engine_pnl_and_expiry_settlement(self):
        from app.backoffice import ReportFilters
        from app.mcx import parse_mcx_bhavcopy
        # C/F: GOLD short 3 lots at 138485; CRUDEOIL 9000 PE long 11100 units (111 lots) at 155.4.
        self.store.mcx.import_report(report([GOLD, OPTION]), "MCX_MOP117_30-10-2026.txt")
        # 02-11: GOLD short bought back at 139000; one PE lot sold and bought again at 160.
        self.store.mcx_daily.import_report(net_position("02-11-2026", [GOLD_BUYBACK, PE_ROUND_TRIP]), "x.txt")
        # 17-11 (the PE's expiry): the PE does not trade; another contract does.
        other = ("SILVER100", "FF", 0, "26-02-2027", 1, 18720.0, 1, 18730.0, 1873.0)
        self.store.mcx_daily.import_report(net_position("17-11-2026", [other]), "x.txt")
        self.store.rebuild_mcx()
        engine = self.store.mcx_backoffice
        days = {r["date"]: r for r in engine.daily(ReportFilters(exchange="MCX"), limit=50)["rows"]}
        # GOLD: 300 units (3 lots x 100) short at 138485 bought back at 139000 -> -154500.
        # PE: the sold 100 units square off the C/F lot at 160 (+460); all 11100 units now marked at 160.
        self.assertAlmostEqual(days["2026-11-02"]["realized_pnl"], -154500 + 460, places=2)
        self.assertAlmostEqual(days["2026-11-02"]["mtm_pnl"], -154500 + 11100 * (160 - 155.4), places=2)
        # Expiry without a bhavcopy: settled at the last broker close up to the expiry day (160).
        self.assertAlmostEqual(days["2026-11-17"]["realized_pnl"], 11000 * (160 - 155.4) + 10, places=2)
        self.assertEqual(days["2026-11-17"]["open_positions"], 0)
        # The PE has no broker close on its expiry day: the expiry-day bhavcopy Close settles it.
        csv = (b"Date,Instrument Name,Symbol,Expiry Date,Option Type,Strike Price,Open,High,Low,Close\n"
               b"17-Nov-2026,OPTFUT,CRUDEOIL,17NOV2026,PE,9000,0,0,0,148.5\n"
               b"17-Nov-2026,FUTCOM,CRUDEOIL,18DEC2026,,0,0,0,0,9800\n")
        self.assertEqual(len(parse_mcx_bhavcopy(csv, "mcx.csv")["rows"]), 1)  # only contracts expiring that day
        result = self.store.mcx_settlements.import_bhavcopy(csv, "mcx.csv")
        self.assertEqual((result["date"], result["settlements"]), ("2026-11-17", 1))
        self.store.rebuild_mcx()
        day = engine.daily(ReportFilters(exchange="MCX", date_from="2026-11-17"))["rows"][0]
        self.assertAlmostEqual(day["realized_pnl"], 11000 * (148.5 - 155.4) + 100 * (148.5 - 160) + 10, places=2)
        self.assertEqual(engine.summary(ReportFilters(exchange="MCX"))["cost_basis"], "CF_CLOSE")

    def test_daily_ru_gives_close_of_untraded_contracts_and_checks_qty(self):
        from app.backoffice import ReportFilters
        self.store.mcx.import_report(report([GOLD, OPTION]), "MCX_MOP117_30-10-2026.txt")
        # 02-11: only the PE trades; GOLD (C/F short 3 lots) is not in the day's net position.
        self.store.mcx_daily.import_report(net_position("02-11-2026", [PE_ROUND_TRIP]), "x.txt")
        self.store.rebuild_mcx()
        engine = self.store.mcx_backoffice
        day = lambda: engine.daily(ReportFilters(exchange="MCX"))["rows"][0]
        self.assertAlmostEqual(day()["mtm_pnl"], 11100 * (160 - 155.4), places=2)  # GOLD stale at 138485
        # The 02-11 R&U report closes GOLD at 139000.
        gold = ("FUTCOMGOLD04DEC2026", "FF", 0, 0, 0, 0, -3, 0, 41834475, 139000, -41700000)
        pe = ("OPTFUTCRUDEOIL17NOV2026", "PE", 9000, 100, 16000, 16000, 11100, 1847276.29, 0, 160, 1776000)
        ru = report([gold, pe]).replace(b"30-10-2026-30-10-2026", b"01-11-2026-02-11-2026")
        with self.assertRaisesRegex(McxError, "on or before the MCX C/F date"):
            self.store.mcx_ru.import_report(report([gold]), "MCX_MOP117_30-10-2026.csv")
        result = self.store.mcx_ru.import_report(ru, "MCX_MOP117_02-11-2026.csv")
        self.assertEqual((result["date"], result["contracts"], result["open_positions"]), ("2026-11-02", 2, 2))
        self.store.rebuild_mcx()
        self.assertAlmostEqual(day()["mtm_pnl"], -300 * (139000 - 138485) + 11100 * (160 - 155.4), places=2)
        check = self.store.mcx_ru.check_positions(engine, "2026-11-02")
        self.assertEqual((check["checked"], check["mismatches"]), (2, 0))
        self.assertEqual([d["date"] for d in self.store.mcx_ru.days()], ["2026-11-02"])

        # The broker's close (net position ClosRate, then R&U Close Rate) wins over the bhavcopy Close.
        csv = (b"Date,Instrument Name,Symbol,Expiry Date,Option Type,Strike Price,Open,High,Low,Close\n"
               b"02-Nov-2026,FUTCOM,GOLD,04DEC2026,,0,0,0,0,139100\n"
               b"02-Nov-2026,OPTFUT,CRUDEOIL,17NOV2026,PE,9000,0,0,0,161\n"
               b"02-Nov-2026,FUTCOM,CRUDEOIL,18DEC2026,,0,0,0,0,9800\n")
        result = self.store.mcx_settlements.import_bhavcopy(csv, "mcx.csv")
        self.assertEqual((result["date"], result["closes"], result["settlements"]), ("2026-11-02", 3, 0))
        self.store.rebuild_mcx()
        self.assertAlmostEqual(day()["mtm_pnl"], -300 * (139000 - 138485) + 11100 * (160 - 155.4), places=2)
        # Without the R&U, GOLD (not traded that day) takes the bhavcopy Close; the PE keeps its ClosRate.
        self.store.db[RU_COLLECTION].delete_many({})
        self.store.rebuild_mcx()
        self.assertAlmostEqual(day()["mtm_pnl"], -300 * (139100 - 138485) + 11100 * (160 - 155.4), places=2)


def trade_file(day, rows):
    """MCX trade-wise file (no header). rows: (COF / FUO, symbol, expiry yyyy-mm-dd, strike, CE / PE / '', B / S, lots, price)."""
    lines = []
    for inst, sym, expiry, strike, opt, side, lots, price in rows:
        cells = [day, day, "CO", "MCXCCL", "MCX", "1", "1", inst, "1", "", sym, "", expiry, expiry, f"{strike:.2f}", opt,
                 sym, "P", "1", "", "", "", "", "", side, str(lots), str(lots), f"{price}", "1", "OR"]
        lines.append(",".join(cells))
    return ("\n".join(lines) + "\n").encode()


class DevolveTests(StoreTests):
    """ITM options open at expiry devolve into the underlying futures at that day's futures close."""

    def setUp(self):
        super().setUp()
        # C/F: CRUDEOIL 9000 PE long 111 lots. 17-11 (its expiry, futures at 8800): the net position closes it
        # at intrinsic 200; 19-11: the futures expire at 8700.
        self.store.mcx.import_report(report([OPTION]), "MCX_MOP117_30-10-2026.txt")
        pe_close = ("CRUDEOIL", "PE", 9000, "17-11-2026", 0, 0.0, 111, 111 * 100 * 200.0, 200.0)
        fut = lambda price: ("CRUDEOIL", "FF", 0, "19-11-2026", 1, 100 * price, 1, 100 * price, price)
        self.store.mcx_daily.import_report(net_position("17-11-2026", [pe_close, fut(8800.0)]), "x.txt")
        self.store.mcx_daily.import_report(net_position("19-11-2026", [fut(8700.0)]), "x.txt")
        self.store.rebuild_mcx()

    def days(self):
        from app.backoffice import ReportFilters
        rows = self.store.mcx_backoffice.daily(ReportFilters(exchange="MCX"), limit=50)["rows"]
        return {r["date"]: r["realized_pnl"] for r in rows}

    def test_without_devolvement_the_futures_leg_is_missing(self):
        days = self.days()
        self.assertAlmostEqual(days["2026-11-17"], 11100 * (200 - 155.4), places=2)
        self.assertAlmostEqual(days["2026-11-19"], 0, places=2)

    def test_trade_file_gives_the_expiry_close_out(self):
        # The exchange trades of 17-11: only the futures round trip; the PE sale is the expiry close-out.
        content = trade_file("2026-11-17", [("COF", "CRUDEOIL", "2026-11-19", 0, "", "B", 1, 8800),
                                            ("COF", "CRUDEOIL", "2026-11-19", 0, "", "S", 1, 8800)])
        self.store.rebuild_mcx()
        result = self.store.mcx_devolve.import_trade_file(content, "MCX_B-117_17112026.csv", self.store.mcx_futures_close)
        self.assertEqual(result["devolved"][0]["sell_lots"], 111)  # long PE -> short futures
        self.assertEqual(result["devolved"][0]["contract"], "CRUDEOIL19NOVFUT")
        self.store.rebuild_mcx()
        days = self.days()
        self.assertAlmostEqual(days["2026-11-17"], 11100 * (200 - 155.4), places=2)
        self.assertAlmostEqual(days["2026-11-19"], 11100 * (8800 - 8700), places=2)  # short at 8800, settled 8700

    def test_days_show_the_expiry_file_status(self):
        status = lambda: {d["date"]: (d["bhavcopy"], d["expiry_day"], d["expiry_file"]) for d in self.store.mcx_daily.days()}
        self.assertEqual(status(), {"2026-11-17": (False, True, False), "2026-11-19": (False, False, False)})
        # A trade file with no expiry close-out still counts as loaded.
        content = trade_file("2026-11-17", [("FUO", "CRUDEOIL", "2026-11-17", 9000, "PE", "S", 111, 200)])
        self.store.rebuild_mcx()
        self.store.mcx_devolve.import_trade_file(content, "MCX_B-117_17112026.csv", self.store.mcx_futures_close)
        self.assertEqual(status()["2026-11-17"], (False, True, True))

    def test_manual_lots_and_delete(self):
        self.store.mcx_devolve.set_lots("2026-11-17", "CRUDEOIL", -111)
        self.store.rebuild_mcx()
        self.assertAlmostEqual(self.days()["2026-11-19"], 11100 * 100, places=2)
        self.store.mcx_devolve.set_lots("2026-11-17", "CRUDEOIL", 0)
        self.store.rebuild_mcx()
        self.assertAlmostEqual(self.days()["2026-11-19"], 0, places=2)

    def test_tradebook_exercise_charges(self):
        from app.backoffice import ReportFilters
        # The exchange trades of 17-11 in expiry_tradebook: only the futures round trip.
        self.store.db["expiry_tradebook"].insert_many([
            {"trade_date": "2026-11-17", "instrument_type": "COF", "symbol": "CRUDEOIL", "expiry": "2026-11-19",
             "strike": None, "option_type": None, "side": side, "lots": 1, "price": 8800.0, "value": 8800.0,
             "source_file": "Trade_MCX_20261117.csv"} for side in "BS"])
        self.store.rebuild_mcx()
        result = self.store.mcx_devolve.import_tradebook("2026-11-17", self.store.mcx_futures_close)
        self.assertEqual((result["devolved"][0]["sell_lots"], result["closeouts"], result["closeout_value"]),
                         (111, 1, 2220000.0))
        self.store.rebuild_mcx()
        row = self.store.mcx_backoffice.daily(ReportFilters(exchange="MCX", date_from="2026-11-17",
                                                            date_to="2026-11-17"))["rows"][0]
        futures = 88 + 17.6 + 36.96 + 1.76 + (36.96 + 1.76) * 0.18
        # 111 long 9000 PE devolved at 8800: CTT on the futures sold (9768), exercise CTT on the
        # intrinsic value (the close-out, 22,20,000 -> 2.22) and the SEBI fee on strike x qty (9,99,00,000).
        devolved = 9768 + 2.22 + 99.9 * 1.18
        self.assertAlmostEqual(row["charges"], futures + devolved, places=2)
        self.assertAlmostEqual(self.days()["2026-11-19"], 11100 * (8800 - 8700), places=2)

    def test_charges_per_day_and_rates(self):
        from app.backoffice import ReportFilters
        from app.mcx import McxChargeStore
        day = ReportFilters(exchange="MCX", date_from="2026-11-17", date_to="2026-11-17")
        # 17-11: PE sold 22,20,000 premium; futures 8,80,000 bought and 8,80,000 sold.
        options = 1110 + 927.96 + 2.22 + (927.96 + 2.22) * 0.18   # CTT, exchange, SEBI, GST
        futures = 88 + 17.6 + 36.96 + 1.76 + (36.96 + 1.76) * 0.18  # CTT, stamp, exchange, SEBI, GST
        row = self.store.mcx_backoffice.daily(day)["rows"][0]
        self.assertAlmostEqual(row["charges"], options + futures, places=2)
        self.assertAlmostEqual(row["charge_detail"]["ctt"], 1198, places=2)
        self.assertAlmostEqual(row["net_mtm"], row["broker_mtm"] - row["charges"], places=2)
        # Devolved futures (111 lots sold at the 8800 close = 9,76,80,000): CTT and SEBI fee (+ GST) only.
        self.store.mcx_devolve.set_lots("2026-11-17", "CRUDEOIL", -111)
        self.store.rebuild_mcx()
        devolved = 9768 + 97.68 * 1.18
        detail = self.store.mcx_backoffice.summary(day)
        self.assertAlmostEqual(detail["charges"], options + futures + devolved, places=2)
        self.assertAlmostEqual(detail["charge_detail"]["stamp"], 17.6, places=2)  # no stamp / exchange charges on them
        self.assertAlmostEqual(detail["charge_detail"]["toc"], 927.96 + 36.96, places=2)
        month = self.store.mcx_backoffice.monthly(ReportFilters(exchange="MCX"))["rows"][0]
        self.assertAlmostEqual(month["charges"], self.store.mcx_backoffice.summary(ReportFilters(exchange="MCX"))["charges"], places=2)
        # A rate change applies to every day.
        McxChargeStore(self.store.db).set_rates({"ctt_opt_sell": 0})
        self.assertAlmostEqual(self.store.mcx_backoffice.daily(day)["rows"][0]["charges"],
                               options + futures + devolved - 1110, places=2)
        with self.assertRaises(Exception):
            McxChargeStore(self.store.db).set_rates({"brokerage": 5})

    def test_event_charges(self):
        from app.mcx import DEFAULT_CHARGE_RATES, event_charges_for
        # ZINCMINI delivery, 60 lots sold at 356.05 (2,13,63,000): exchange charges + SEBI only.
        delivery = event_charges_for(DEFAULT_CHARGE_RATES, "DELIVERY", 0, 21363000)
        self.assertEqual((delivery["ctt"], delivery["stamp"]), (0.0, 0.0))
        self.assertAlmostEqual(delivery["toc"], 448.623, places=3)
        self.assertAlmostEqual(delivery["charges"], (448.623 + 21.363) * 1.18, places=3)
        devolved = event_charges_for(DEFAULT_CHARGE_RATES, "DEVOLVED", 1e7, 2e7)
        self.assertEqual((devolved["ctt"], devolved["toc"], devolved["stamp"]), (2000.0, 0.0, 0.0))
        self.assertAlmostEqual(devolved["sebi"], 0.0)  # on the options' strike x qty instead (EXERCISE)

    def test_gross_lots_delivery_and_final_price(self):
        # Gross devolvement: 150 bought, 261 sold = net -111 lots; P&L as the net, quantities as booked.
        self.store.mcx_devolve.set_entry("2026-11-17", "CRUDEOIL", 150, 261)
        self.store.rebuild_mcx()
        self.assertAlmostEqual(self.days()["2026-11-19"], 11100 * 100, places=2)
        # The exchange's final settlement price beats the broker's expiry-day close.
        self.store.mcx_settlements.set_final_price("CRUDEOIL19NOVFUT", 8600)
        self.store.rebuild_mcx()
        self.assertAlmostEqual(self.days()["2026-11-19"], 11100 * 200, places=2)
        self.store.mcx_settlements.set_final_price("CRUDEOIL19NOVFUT", 0)
        # A delivery allocation of the futures itself: 1 more lot sold at the day's close (8800).
        self.store.mcx_devolve.set_entry("2026-11-17", "CRUDEOIL", 0, 1, "DELIVERY", "CRUDEOIL19NOVFUT")
        self.store.rebuild_mcx()
        self.assertAlmostEqual(self.days()["2026-11-19"], 11200 * 100, places=2)
        with self.assertRaisesRegex(McxError, "kind must be"):
            self.store.mcx_devolve.set_entry("2026-11-17", "CRUDEOIL", 1, 0, "OTHER")
