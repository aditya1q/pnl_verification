"""HKKR net position files (.xlsx, "HKKR GLOBAL PRIVATE LIMITED"): parsed into the same rows as the
Motilal reports, so the import, P&L and comparison code is shared.

Two layouts, told apart by their header row:

- NSE / BSE "Client - Scrip Wise Net Position" (sheet ``fonetpos``; e.g. 10412NSE.xlsx, 10412BSE.xlsx):
  Instrument (FUTN-NIFTY / OPTN-SENSEX ...), Exp.Date, Strike Price, Option, Buy.Qty, Buy Value, Sell Qty,
  Sell Value, Net.Qty, Net Value, Avg.Rate, Clos.Price, Profit/Loss, Net Qty in Units. Qty in units.
- MCX "Days Net Position" (sheet ``conetpos``; e.g. 01122026_MCX_NP.xlsx): Instrument (FUT-CRUDEOIL /
  OPT-CRUDEOIL-7500.00-CE), Exp.Date, Buy.Qty, Buy Value, Sell Qty, Sell Value, Net.Qty, Net Value,
  Avg.Rate, Clos.Price, Profit/Loss, Multi., ... Qty in lots, values in rupees.

HKKR reports the account from the other side: its Buy columns are the account's sales and its Sell
columns the purchases, and Net Qty, Net Value and Profit/Loss have the opposite sign (checked contract by
contract against Motilal's report of the same day). Every row is checked as printed, then flipped:
buy <-> sell (qty and value), net qty / net value / P&L negated. Close and Avg rate are unchanged, except
that the MCX Avg Rate is stored positive, as Motilal prints it (HKKR prints some MCX options negative).

The C/F comes as HKKR's "Arbitrager Statement" (e.g. 10412_nse_25112026.xlsx, mcx carry 25112026.xlsx), one file
per exchange: see ``parse_hkkr_statement``.
"""

from __future__ import annotations

import functools
import io
import re
from datetime import date, timedelta
from decimal import Decimal

from .carry_forward import MONTHS, _strike

MARK = "HKKR GLOBAL"
DATE_RANGE = re.compile(r"From\s*:?\s*(\d\d)-(\d\d)-(\d{4})\s+To\s*:?\s*(\d\d)-(\d\d)-(\d{4})", re.IGNORECASE)
FO_INSTRUMENTS = {"FUTN": "FUTIDX", "OPTN": "OPTIDX", "FUTS": "FUTSTK", "OPTS": "OPTSTK"}
TOLERANCE = Decimal("0.05")
STATEMENT = "ARBITRAGER STATEMENT"
STATEMENT_EXCHANGES = {"NFO": "NSE", "BFO": "BSE", "MCXCO": "MCX"}
STATEMENT_HEADER = (["Symbol", "Exchange", "Strike", "Option", "Expiry", "Buy", "Sale", "Net", "Buy", "Sale", "Net",
                     "Avg", "Close", "Close", "Net Profit"],
                    ["", "", "Price", "Type", "Date", "Qty", "Qty", "Qty", "Value", "Value", "Value", "Rate", "Price",
                     "Value", "Loss"])
INDEX_UNDERLYINGS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "SENSEX50"}


class HkkrError(ValueError):
    pass


def _rows(content):
    """The first sheet as lists of cell values, or None if this is not an .xlsx file."""
    if not isinstance(content, (bytes, bytearray)) or content[:2] != b"PK":
        return None
    rows = _sheet_rows(bytes(content))
    return None if rows is None else [list(row) for row in rows]


@functools.lru_cache(maxsize=2)
def _sheet_rows(content):
    """One upload asks for the sheet several times (which broker, which layout, then the parser): the
    workbook is opened once per file content."""
    import openpyxl
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:
        return None
    try:
        return tuple(tuple(row) for row in book.worksheets[0].iter_rows(values_only=True))
    finally:
        book.close()


def _text(value):
    return "" if value is None else str(value).strip()


def is_hkkr_report(content):
    """True for an HKKR net position .xlsx (NSE / BSE or MCX)."""
    rows = _rows(content)
    return bool(rows) and any(MARK in _text(c).upper() for row in rows[:5] for c in row)


def _is_statement(rows):
    return any(STATEMENT in _text(c).upper() for row in rows[:5] for c in row)


def is_hkkr_statement(content):
    """True for HKKR's "Arbitrager Statement" .xlsx (its C/F file)."""
    rows = _rows(content)
    return bool(rows) and any(MARK in _text(c).upper() for row in rows[:5] for c in row) and _is_statement(rows)


def hkkr_layout(content):
    """"FO" (NSE / BSE), "MCX", "STATEMENT" (the C/F statement), or None (not an HKKR file)."""
    rows = _rows(content)
    if not rows or not any(MARK in _text(c).upper() for row in rows[:5] for c in row):
        return None
    if _is_statement(rows):
        return "STATEMENT"
    header = _header(rows)[1]
    if header is None:
        return None
    return "FO" if "Strike Price" in header else "MCX" if "Multi." in header else None


def _header(rows):
    for index, row in enumerate(rows[:20]):
        cells = [_text(c) for c in row]
        if "Instrument" in cells and "Buy Value" in cells and "Sell Value" in cells:
            return index, {name: i for i, name in enumerate(cells) if name}
    return None, None


def _as_of(rows):
    for row in rows[:6]:
        found = DATE_RANGE.search(" ".join(_text(c) for c in row))
        if found:
            start = f"{found.group(3)}-{found.group(2)}-{found.group(1)}"
            end = f"{found.group(6)}-{found.group(5)}-{found.group(4)}"
            if start != end:
                raise HkkrError(f"the report covers {start} to {end}; upload a single-day report.")
            return start
    raise HkkrError("report date ('Date : From dd-mm-yyyy To dd-mm-yyyy') not found.")


def _client(rows):
    for row in rows[:10]:
        for cell in row:
            found = re.match(r"Client\s*:\s*(.+)", _text(cell))  # "Client : 10412 MOFSL" (not the title row)
            if found:
                return " ".join(re.split(r"\s+Fin\.?\s*Balance", found.group(1))[0].split())
    return None


def _num(value, line, column):
    if value is None or _text(value) == "":
        return Decimal(0)
    try:
        return Decimal(_text(value).replace(",", ""))
    except Exception as exc:
        raise HkkrError(f"line {line}: unreadable {column} {value!r}") from exc


def _expiry(value, line):
    """'01-12-2026' (or a date cell) -> '01 DEC 2026'."""
    if hasattr(value, "strftime"):
        return f"{value.day:02d} {MONTHS[value.month - 1]} {value.year}"
    try:
        day, month, year = re.split(r"[-/.]", _text(value))
        return f"{int(day):02d} {MONTHS[int(month) - 1]} {int(year)}"
    except (ValueError, IndexError) as exc:
        raise HkkrError(f"line {line}: unreadable Exp.Date {value!r}") from exc


def _flip(printed):
    """HKKR's printed figures -> the account's (see the module docstring)."""
    return {"buy_qty": printed["sell_qty"], "buy_value": printed["sell_value"],
            "sell_qty": printed["buy_qty"], "sell_value": printed["buy_value"],
            "net_qty": -printed["net_qty"], "net_value": -printed["net_value"], "mtm": -printed["pl"],
            "avg_rate": printed["avg_rate"], "close_rate": printed["close_rate"]}


def _printed(row, col, line):
    names = {"buy_qty": "Buy.Qty", "buy_value": "Buy Value", "sell_qty": "Sell Qty", "sell_value": "Sell Value",
             "net_qty": "Net.Qty", "net_value": "Net Value", "avg_rate": "Avg.Rate", "close_rate": "Clos.Price",
             "pl": "Profit/Loss"}
    missing = [c for c in names.values() if c not in col]
    if missing:
        raise HkkrError(f"columns missing: {', '.join(missing)}")
    values = {k: _num(row[col[c]] if col[c] < len(row) else None, line, c) for k, c in names.items()}
    if values["buy_qty"] - values["sell_qty"] != values["net_qty"]:
        raise HkkrError(f"line {line}: Buy.Qty - Sell Qty does not equal Net.Qty")
    if abs(values["sell_value"] - values["buy_value"] - values["net_value"]) > TOLERANCE:
        raise HkkrError(f"line {line}: Sell Value - Buy Value does not equal Net Value")
    return values


def _totals_row(rows, start, label_cells=2):
    """The first '** Totals' / '* Totals' row after the header."""
    for row in rows[start:]:
        if any("Totals" in _text(c) for c in row[:label_cells]):
            return row
    return None


def parse_hkkr_fo(content):
    """HKKR NSE / BSE net position -> {as_of, client, rows, totals} like closing_rates.parse_report."""
    rows = _rows(content)
    if rows is None:
        raise HkkrError("not an .xlsx file.")
    start, col = _header(rows)
    if col is None and _is_statement(rows):
        raise HkkrError("this is the HKKR Arbitrager Statement, the Carry Forward file; upload it with "
                        "'Upload C/F', not as a day's net position.")
    if col is None:
        raise HkkrError("column header row (Instrument, Exp.Date, ... Clos.Price) not found.")
    if "Strike Price" not in col:
        raise HkkrError("this is the HKKR MCX net position; upload it under MCX, not NSE / BSE.")
    as_of, client = _as_of(rows), _client(rows)
    out = []
    for number, row in enumerate(rows[start + 1:], start=start + 2):
        instrument = _text(row[col["Instrument"]]) if row else ""
        if "-" not in instrument or instrument.startswith("*"):
            continue
        kind, underlying = instrument.split("-", 1)
        if kind not in FO_INSTRUMENTS:
            raise HkkrError(f"line {number}: unknown instrument {instrument!r}")
        printed = _printed(row, col, number)
        if abs(printed["net_value"] + printed["net_qty"] * printed["close_rate"] - printed["pl"]) > Decimal("1"):
            raise HkkrError(f"line {number}: Profit/Loss does not equal Net Value + Net.Qty x Clos.Price")
        option = _text(row[col["Option"]]).upper()
        strike_text = _text(row[col["Strike Price"]]) if option else ""
        out.append({
            "line": number, "instrument_name": FO_INSTRUMENTS[kind], "underlying": underlying.strip().upper(),
            "expiry": _expiry(row[col["Exp.Date"]], number), "strike": _strike(strike_text),
            "option_type": option or "FX", "strike_price": Decimal(strike_text) if strike_text else Decimal(0),
            "report_exchange": "HKKR", **_flip(printed),
        })
        out[-1]["net_qty"] = int(out[-1]["net_qty"])
        for field in ("buy_qty", "sell_qty"):
            out[-1][field] = int(out[-1][field])
    if not out:
        raise HkkrError("no contract rows found in the report.")
    total = _totals_row(rows, start + 1)
    if total is None:
        raise HkkrError("report totals row ('* Totals') not found; the file may be incomplete.")
    printed = {k: _num(total[col[c]], "totals", c) for k, c in (
        ("buy_qty", "Buy.Qty"), ("buy_value", "Buy Value"), ("sell_qty", "Sell Qty"), ("sell_value", "Sell Value"))}
    totals = {"buy_qty": int(printed["sell_qty"]), "buy_value": printed["sell_value"],
              "sell_qty": int(printed["buy_qty"]), "sell_value": printed["buy_value"]}
    return {"as_of": as_of, "client": client, "rows": out, "totals": totals}


def parse_hkkr_mcx(content, check_lot_sizes, as_of_hint=None):
    """HKKR MCX net position -> {as_of, client, rows, totals, charges} like mcx.parse_net_position.
    ``check_lot_sizes(rows, pnl_field, label, error)`` (mcx.check_lot_sizes) gives each row its lot size,
    learns a new commodity's from its open rows and checks Profit/Loss = Net Value + Net Qty x close x lot."""
    rows = _rows(content)
    if rows is None:
        raise HkkrError("not an .xlsx file.")
    start, col = _header(rows)
    if col is None and _is_statement(rows):
        raise HkkrError("this is the HKKR Arbitrager Statement, the Carry Forward file; upload it with "
                        "'Upload C/F', not as a day's net position.")
    if col is None:
        raise HkkrError("column header row (Instrument, Exp.Date, ... Clos.Price) not found.")
    if "Strike Price" in col:
        raise HkkrError("this is the HKKR NSE / BSE net position; upload it under NSE / BSE, not MCX.")
    as_of, client = _as_of(rows), _client(rows)
    if as_of_hint and as_of_hint != as_of:
        raise HkkrError(f"the file is for {as_of}, but {as_of_hint} was chosen.")
    out, seen = [], {}
    for number, row in enumerate(rows[start + 1:], start=start + 2):
        instrument = _text(row[col["Instrument"]]) if row else ""
        if "-" not in instrument or instrument.startswith("*"):
            continue
        parts = instrument.split("-")
        kind, underlying = parts[0].upper(), parts[1].strip().upper()
        if kind == "FUT" and len(parts) == 2:
            option_type, strike_text = "FX", ""
        elif kind == "OPT" and len(parts) == 4 and parts[3].upper() in ("CE", "PE"):
            option_type, strike_text = parts[3].upper(), parts[2]
        else:
            raise HkkrError(f"line {number}: unknown instrument {instrument!r}")
        if not re.fullmatch(r"[A-Z0-9]+", underlying):
            raise HkkrError(f"line {number}: unreadable MCX commodity {underlying!r}")
        printed = _printed(row, col, number)
        if printed["net_qty"] and printed["close_rate"] <= 0:
            raise HkkrError(f"line {number}: open position without a Clos.Price")
        expiry = _expiry(row[col["Exp.Date"]], number)
        strike = _strike(strike_text)
        key = (underlying, expiry, str(strike), option_type)
        if key in seen:
            raise HkkrError(f"line {number}: duplicate contract (also on line {seen[key]})")
        seen[key] = number
        out.append({"line": number, "underlying": underlying, "option_type": option_type, "expiry": expiry,
                    "strike": strike, "strike_price": Decimal(strike_text) if strike_text else Decimal(0),
                    "instrument_name": "FUTCOM" if option_type == "FX" else "OPTFUT",
                    **_flip(printed)})
        out[-1]["avg_rate"] = abs(out[-1]["avg_rate"])
    if not out:
        raise HkkrError("no MCX contract rows found in the report.")
    # Flipped, Profit/Loss (mtm) = Net Value + Net Qty x close x lot holds as printed (all three change sign).
    learned, pending = check_lot_sizes(out, "mtm", "Profit/Loss", HkkrError)
    total = _totals_row(rows, start + 1)
    if total is None:
        raise HkkrError("report totals row ('** Totals') not found; the file may be incomplete.")
    printed = {k: _num(total[col[c]], "totals", c) for k, c in (
        ("buy_value", "Buy Value"), ("sell_value", "Sell Value"), ("net_value", "Net Value"), ("pl", "Profit/Loss"))}
    totals = {"buy_value": printed["sell_value"], "sell_value": printed["buy_value"],
              "net_value": -printed["net_value"], "mtm": -printed["pl"]}
    for name, value in totals.items():
        parsed = sum(r[name] for r in out)
        if abs(parsed - value) > max(TOLERANCE, Decimal("0.005") * len(out)):
            raise HkkrError(f"rows do not add up to the report's Totals {name}: rows {parsed}, report {value}.")
    return {"as_of": as_of, "client": client, "rows": out, "totals": totals, "charges": {},
            "learned_lot_sizes": learned, "pending_lot_sizes": pending}


def parse_hkkr_statement(content, check_lot_sizes=None):
    """HKKR "Arbitrager Statement From D To D" -> the Carry Forward at the close of the trading day before D.

    The statement lists the positions brought forward into day D (checked contract by contract against
    Motilal's open positions at the previous close): Avg Rate is the previous close the position is carried
    at, Close Price is D's close and Net Profit Loss = Net Value + Close Value is D's MTM of the position.
    D's own trades are not in it, so the C/F date is the day before D (``as_of``) and the P&L starts from D's
    net position. Like HKKR's net positions it is printed from the other side, and is flipped the same way.

    Checked as printed, row by row: one side only (Buy or Sale), Buy - Sale = Net Qty, Sale Value - Buy Value
    = Net Value = Net Qty x Avg Rate (x lot), Close Value = Net Qty x Close Price, and Net Profit = Net Value
    + Close Value (x lot for MCX: ``check_lot_sizes``, mcx.check_lot_sizes, gives MCX rows their lot size and
    learns a new commodity's). The rows must add up to the '** Totals' row.

    Returns {statement_date, as_of, client, exchanges, rows, totals, learned_lot_sizes, pending_lot_sizes};
    rows are in the account's terms with close_rate = the C/F price (Avg Rate)."""
    rows = _rows(content)
    if rows is None:
        raise HkkrError("not an .xlsx file.")
    if not _is_statement(rows):
        raise HkkrError("not an HKKR Arbitrager Statement.")
    start = None
    for index, row in enumerate(rows[:20]):
        if [_text(c) for c in row[:15]] == STATEMENT_HEADER[0]:
            start = index
            break
    if start is None or [_text(c) for c in rows[start + 1][:15]] != STATEMENT_HEADER[1]:
        raise HkkrError("column header (Symbol, Exchange, Strike Price, Option Type, Expiry Date, Buy Qty, Sale Qty, "
                        "Net Qty, Buy Value, Sale Value, Net Value, Avg Rate, Close Price, Close Value, Net Profit "
                        "Loss) not found; the statement layout may have changed.")
    statement_date, client = _as_of(rows), _client(rows)
    names = ("buy_qty", "sell_qty", "net_qty", "buy_value", "sell_value", "net_value", "avg_rate", "close_rate",
             "close_value", "pl")
    labels = ("Buy Qty", "Sale Qty", "Net Qty", "Buy Value", "Sale Value", "Net Value", "Avg Rate", "Close Price",
              "Close Value", "Net Profit Loss")
    out, seen, total = [], {}, None
    for number, row in enumerate(rows[start + 2:], start=start + 3):
        first = _text(row[0]) if row else ""
        if first.startswith("**") and "Totals" in first:  # the report's '** Totals' (not '* Client Totals-')
            total = row
            break
        exchange_code = _text(row[1]).upper() if len(row) > 1 else ""
        if not first or first.startswith("*") or (not exchange_code and not any(row[5:15])):
            continue
        if exchange_code not in STATEMENT_EXCHANGES:
            raise HkkrError(f"line {number}: unknown exchange {exchange_code!r} for {first}")
        exchange = STATEMENT_EXCHANGES[exchange_code]
        underlying = first.upper()
        if not re.fullmatch(r"[A-Z0-9&-]+", underlying):
            raise HkkrError(f"line {number}: unreadable symbol {first!r}")
        p = {k: _num(row[5 + i] if 5 + i < len(row) else None, number, labels[i]) for i, k in enumerate(names)}
        if p["buy_qty"] - p["sell_qty"] != p["net_qty"]:
            raise HkkrError(f"line {number}: Buy Qty - Sale Qty does not equal Net Qty")
        if p["buy_qty"] and p["sell_qty"]:
            raise HkkrError(f"line {number}: both Buy and Sale on {underlying}; this statement includes the day's "
                            "trades. Upload the statement of the positions brought forward (opening positions).")
        if abs(p["sell_value"] - p["buy_value"] - p["net_value"]) > TOLERANCE:
            raise HkkrError(f"line {number}: Sale Value - Buy Value does not equal Net Value")
        if abs(p["net_qty"] * p["close_rate"] - p["close_value"]) > Decimal("1"):
            raise HkkrError(f"line {number}: Close Value does not equal Net Qty x Close Price")
        if p["net_qty"] and p["close_rate"] <= 0:
            raise HkkrError(f"line {number}: open position without a Close Price")
        option = _text(row[3]).upper()
        if option in ("FF", "FX", "FUT", ""):
            option = "FX"
        elif option not in ("CE", "PE"):
            raise HkkrError(f"line {number}: unknown Option Type {_text(row[3])!r}")
        strike_text = _text(row[2])
        try:
            strike_price = Decimal(strike_text or 0)
        except Exception as exc:
            raise HkkrError(f"line {number}: unreadable Strike Price {strike_text!r}") from exc
        if option == "FX":
            if strike_price:
                raise HkkrError(f"line {number}: future with a Strike Price")
            strike = 0
        else:
            strike = _strike(format(strike_price.normalize(), "f"))
        if exchange == "MCX":
            instrument = "FUTCOM" if option == "FX" else "OPTFUT"
        else:
            index = underlying in INDEX_UNDERLYINGS
            instrument = ("FUTIDX" if index else "FUTSTK") if option == "FX" else ("OPTIDX" if index else "OPTSTK")
            if exchange == "NSE" and underlying in ("SENSEX", "BANKEX", "SENSEX50") or \
                    exchange == "BSE" and underlying not in ("SENSEX", "BANKEX", "SENSEX50"):
                raise HkkrError(f"line {number}: {underlying} on {exchange_code} is not supported (the app files "
                                "SENSEX / BANKEX / SENSEX50 under BSE and everything else under NSE).")
            if abs(p["net_value"] + p["close_value"] - p["pl"]) > Decimal("1"):
                raise HkkrError(f"line {number}: Net Profit Loss does not equal Net Value + Close Value")
            if abs(abs(p["net_value"]) - abs(p["net_qty"]) * p["avg_rate"]) > Decimal("1"):
                raise HkkrError(f"line {number}: Net Value does not equal Net Qty x Avg Rate")
        expiry = _expiry(row[4], number)
        key = (exchange, underlying, expiry, str(strike), option)
        if key in seen:
            raise HkkrError(f"line {number}: duplicate contract (also on line {seen[key]})")
        seen[key] = number
        flipped = _flip(p)
        flipped["avg_rate"] = abs(flipped["avg_rate"])
        for field in ("buy_qty", "sell_qty", "net_qty"):
            flipped[field] = int(flipped[field])
        out.append({"line": number, "exchange": exchange, "instrument_name": instrument, "underlying": underlying,
                    "expiry": expiry, "strike": strike, "option_type": option, "strike_price": strike_price,
                    "report_exchange": exchange_code, "option_value": Decimal(0), **flipped})
    if not out:
        raise HkkrError("no position rows found in the statement.")
    if total is None:
        raise HkkrError("statement totals row ('** Totals') not found; the file may be incomplete.")

    learned, pending = {}, []
    mcx_rows = [r for r in out if r["exchange"] == "MCX"]
    if mcx_rows:
        if check_lot_sizes is None:
            raise HkkrError("this is the HKKR MCX statement; upload it as the MCX C/F, not NSE / BSE.")
        # Flipped, mtm = -Net Profit and Net Profit = Net Value + Net Qty x Close x lot (all three change sign).
        learned, pending = check_lot_sizes(mcx_rows, "mtm", "Net Profit Loss", HkkrError)
        for r in mcx_rows:
            lot = r["lot_size"]
            if lot is not None and abs(abs(r["net_value"]) - abs(r["net_qty"]) * r["avg_rate"] * lot) > \
                    max(Decimal("1"), abs(r["net_qty"]) * lot * Decimal("0.005")):
                raise HkkrError(f"line {r['line']}: Net Value does not equal Net Qty x Avg Rate x lot ({lot})")

    printed = {k: _num(total[5 + i] if 5 + i < len(total) else None, "totals", labels[i])
               for i, k in enumerate(names) if k in ("buy_qty", "sell_qty", "net_qty", "buy_value", "sell_value",
                                                     "net_value", "close_value", "pl")}
    totals = {"buy_qty": int(printed["sell_qty"]), "sell_qty": int(printed["buy_qty"]),
              "net_qty": -int(printed["net_qty"]), "buy_value": printed["sell_value"],
              "sell_value": printed["buy_value"], "net_value": -printed["net_value"], "mtm": -printed["pl"]}
    for name, value in totals.items():
        parsed = sum(r[name] for r in out)
        if abs(parsed - value) > max(TOLERANCE, Decimal("0.005") * len(out)):
            raise HkkrError(f"rows do not add up to the statement's Totals {name}: rows {parsed}, statement {value}.")

    # As the C/F: carried at the Avg Rate (the previous close); the statement day's close and MTM kept aside.
    for r in out:
        r["statement_close"], r["statement_pnl"] = r["close_rate"], r["mtm"]
        r["close_rate"], r["mtm"] = r["avg_rate"], Decimal(0)
    as_of = (date.fromisoformat(statement_date) - timedelta(days=1)).isoformat()
    return {"statement_date": statement_date, "as_of": as_of, "client": client,
            "exchanges": sorted({r["exchange"] for r in out}), "rows": out, "totals": totals,
            "learned_lot_sizes": learned, "pending_lot_sizes": pending}
