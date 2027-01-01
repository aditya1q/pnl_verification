"""MCX (commodity derivatives) Carry Forward, kept apart from NSE / BSE.

The MCX C/F is the broker's "MCX Realised & Unrealised" report for the C/F
date (e.g. MCX_MOP117_30-10-2026.XLS). Each contract with a non-zero
Unrealised Qty is an open position, carried in at that day's Close Rate.

MCX values are not always price x quantity: the broker's Close Value is
Unrealised Qty x Close Rate x the commodity's multiplier (GOLD is quoted per
10 g but traded per lot, ALUMINIUM per kg in tonnes, ...). ``MULTIPLIERS``
holds the multiplier per underlying; every open row is checked against the
report's own Close Value, so a wrong or missing multiplier stops the import.

Before anything is stored the report is checked: every contract row must
parse, no contract may appear twice, every open position needs a positive
Close Rate and must match its Close Value, and the rows must add up to the
report's TOTALS row. Positions are stored in their own collection
(``mcx_carry_forward``), so an MCX import never touches the NSE / BSE C/F.
"""
from __future__ import annotations

import csv
import io
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from pymongo import ASCENDING, DESCENDING, UpdateOne

from .backoffice import Backoffice, ReportFilters, normalize_strike
from .hkkr import HkkrError, hkkr_layout, is_hkkr_statement, parse_hkkr_mcx, parse_hkkr_statement
from .mcx_contracts import LOT_SIZES, lot_from_bhavcopy, lot_from_rows  # noqa: F401 (LOT_SIZES re-exported)
from .carry_forward import MONTHS, CarryForwardError, CarryForwardStore, _strike, _symbol
from .charges import CHARGE_FIELDS, CRORE, ChargeRateStore, day_charges_for, event_charges_for  # noqa: F401 (re-exported)

EXCHANGE = "MCX"

# Close Value / (Unrealised Qty x Close Rate), per underlying, as the broker reports it.
MULTIPLIERS = {
    "ALUMINI": 1000, "ALUMINIUM": 1000, "LEAD": 1000, "LEADMINI": 1000, "ZINC": 1000, "ZINCMINI": 1000,
    "GOLD": 100,
    "GOLDM": Decimal("0.1"), "GOLDTEN": Decimal("0.1"), "SILVER100": Decimal("0.1"),
    "GOLDGUINEA": Decimal("0.125"),
    "COPPER": 1, "CRUDEOIL": 1, "CRUDEOILM": 1, "GOLDPETAL": 1, "NATGASMINI": 1, "NATURALGAS": 1,
    "SILVER": 1, "SILVERM": 1, "SILVERMIC": 1,
}
# "FUTCOMGOLD04DEC2026", "OPTFUTSILVER10026FEB2027" (underlying SILVER100): the expiry is the last 9 characters.
SECURITY = re.compile(r"^(FUTCOM|FUTIDX|FUTENR|OPTFUT|OPTCOM|OPTIDX|OPTENR)([A-Z0-9]+?)(\d\d)([A-Z]{3})(\d{4})$")
TITLE_DATES = re.compile(r"(\d\d)-(\d\d)-(\d{4})\s*-\s*(\d\d)-(\d\d)-(\d{4})")
FILE_DATE = re.compile(r"(\d\d)-(\d\d)-(\d{4})")
TITLE_CLIENT = re.compile(r"Client:\s*([A-Z0-9]+)\s*\(\s*([A-Z0-9]*)\s*\)")
COLUMNS = {
    "Client Code": "client_code", "Security Name": "security", "Option Type": "option", "Strike Price": "strike",
    "Realised Qty": "realised_qty", "Realised Buy Value": "realised_buy_value",
    "Realised Sell Value": "realised_sell_value", "Realised P&L": "realised_pnl",
    "Unrealised Qty": "qty", "Unrealised Buy Value": "unrealised_buy_value",
    "Unrealised Sell Value": "unrealised_sell_value", "Unrealised Value": "unrealised_value",
    "Close Rate": "close_rate", "Close Value": "close_value",
    "Unrealised With Closing P&L": "unrealised_closing_pnl", "Unrealised P&L": "unrealised_pnl",
    "Realised+Unrealised": "total_pnl", "MTM": "mtm",
}
REQUIRED = ("Security Name", "Option Type", "Strike Price", "Unrealised Qty", "Unrealised Buy Value",
            "Unrealised Sell Value", "Close Rate", "Close Value")
# Columns summed and compared with the report's TOTALS row.
TOTAL_FIELDS = ("realised_qty", "realised_buy_value", "realised_sell_value", "qty",
                "unrealised_buy_value", "unrealised_sell_value")
ROW_TOLERANCE = Decimal("0.05")


class McxError(CarryForwardError):
    pass


def _decimal(text):
    text = str(text if text is not None else "").replace(",", "").strip()
    if not text:
        return Decimal(0)
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise McxError(f"not a number: {text!r}") from exc


def _cell_text(value):
    """One spreadsheet cell as text: whole numbers without ".0", dates as DD-MM-YYYY."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, date):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, float):
        return repr(value) if value != int(value) else str(int(value))
    return str(value).strip()


def _cells(content, filename):
    """The report as rows of text cells.

    The format is detected from the content, not the extension (brokers often save
    CSV or tab text as ".xls"): .xlsx (zip), old .xls (OLE), else CSV / tab text.
    """
    if content[:2] == b"PK":
        import openpyxl
        try:
            book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:
            raise McxError(f"cannot read the Excel file ({exc}). Save it again as .xlsx or CSV.") from exc
        sheet = book.worksheets[0]
        rows = [[_cell_text(v) for v in row] for row in sheet.iter_rows(values_only=True)]
        book.close()
        return rows
    if content[:4] == b"\xd0\xcf\x11\xe0":
        import xlrd
        try:
            with open(os.devnull, "w") as quiet:  # xlrd prints harmless OLE warnings for these files
                book = xlrd.open_workbook(file_contents=content, logfile=quiet)
        except Exception as exc:
            raise McxError(f"cannot read the Excel file ({exc}). Upload the broker's .XLS as downloaded.") from exc
        sheet = book.sheet_by_index(0)
        rows = []
        for r in range(sheet.nrows):
            row = []
            for c, value in enumerate(sheet.row_values(r)):
                if sheet.cell_type(r, c) == xlrd.XL_CELL_DATE:
                    value = xlrd.xldate_as_datetime(value, book.datemode)
                row.append(_cell_text(value))
            rows.append(row)
        return rows
    text = content.decode("utf-8-sig", errors="replace")
    if text.lstrip()[:1] == "<":
        raise McxError("this file is a web page (HTML), not a spreadsheet. Open it in Excel and save as .xlsx or CSV.")
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = "\t" if "\t" in text else (";" if first.count(";") > first.count(",") else ",")
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def parse_report(content, filename=None, as_of_hint=None):
    """Parse and verify an MCX Realised & Unrealised report.

    ``as_of_hint`` ("YYYY-MM-DD") is the date chosen by the user. It is used when
    the file carries no date (pasted text without the title rows, no date in the
    file name) and must agree with the report's own date when it has one.

    Returns {"as_of", "date_from", "client", "rows", "totals"}; raises McxError
    when the report is incomplete, does not add up or has an unknown commodity.
    """
    lines = _cells(content, filename)
    date_from = as_of = client = None
    header = None
    for cells in lines:
        joined = " ".join(c for c in cells if c)
        if "Realised & Unrealised" in joined:
            found = TITLE_DATES.search(joined)
            if found and as_of is None:
                d1, m1, y1, d2, m2, y2 = found.groups()
                date_from, as_of = f"{y1}-{m1}-{d1}", f"{y2}-{m2}-{d2}"
            who = TITLE_CLIENT.search(joined)
            if who and client is None:
                client = " / ".join(part for part in who.groups() if part)
        if "Security Name" in cells and "Unrealised Qty" in cells:
            header = cells
            break
    if header is None:
        raise McxError("column header row (Security Name ... Unrealised Qty) not found; "
                       "is this an 'MCX Realised & Unrealised' report?")
    if as_of is None:  # pasted / re-saved text without the title rows: the file name, else the chosen date
        found = FILE_DATE.search(filename or "")
        if found:
            day, month, year = found.groups()
            date_from = as_of = f"{year}-{month}-{day}"
        elif as_of_hint:
            date_from = as_of = as_of_hint
        else:
            raise McxError("report date not found in the file. Pick the C/F date and import again "
                           "(or upload the broker's .XLS, which has the date in its title row).")
    if as_of_hint and as_of_hint != as_of:
        raise McxError(f"the file is for {as_of}, but {as_of_hint} was chosen as the C/F date.")
    col = {name: header.index(name) for name in COLUMNS if name in header}
    missing = [name for name in REQUIRED if name not in col]
    if missing:
        raise McxError(f"report columns missing: {', '.join(missing)}")

    rows, totals, errors, unknown = [], None, [], set()
    start = lines.index(header) + 1
    for number, cells in enumerate(lines[start:], start=start + 1):
        cell = lambda name: cells[col[name]] if name in col and col[name] < len(cells) else ""  # noqa: E731
        first = cells[0] if cells else ""
        if first.upper().startswith("TOTAL"):
            totals = {field: _decimal(cell(name)) for name, field in COLUMNS.items() if field in TOTAL_FIELDS}
            break
        security = cell("Security Name")
        if not security:
            continue
        match = SECURITY.match(security)
        if not match:
            errors.append(f"line {number}: unreadable Security Name {security!r}")
            continue
        instrument, underlying, day, month, year = match.groups()
        if month not in MONTHS:
            errors.append(f"line {number}: unreadable expiry month in {security!r}")
            continue
        option = cell("Option Type").upper()
        is_option = instrument.startswith("OPT")
        if is_option and option not in ("CE", "PE"):
            errors.append(f"line {number}: option {security} without CE / PE")
            continue
        try:
            row = {"line": number, "instrument_name": instrument, "underlying": underlying, "security": security,
                   "expiry": f"{day} {month} {year}", "option_type": option if is_option else "FX"}
            for name, field in COLUMNS.items():
                if field in ("client_code", "security", "option") or name not in col:
                    continue
                row[field] = _decimal(cell(name))
        except McxError as exc:
            errors.append(f"line {number}: {exc}")
            continue
        row["client_code"] = cell("Client Code")
        row["strike_price"] = row.pop("strike") if is_option else Decimal(0)
        row["strike"] = _strike(str(row["strike_price"]) if is_option else "")
        rows.append(row)
    if errors:
        raise McxError(f"{len(errors)} row(s) could not be read. First: {errors[0]}")
    if not rows:
        raise McxError("no contract rows found in the report.")
    if totals is None:
        raise McxError("TOTALS row not found; the file may be incomplete.")

    seen, multipliers = {}, dict(MULTIPLIERS)
    for row in rows:
        key = (row["underlying"], row["expiry"], row["strike"], row["option_type"])
        if key in seen:
            raise McxError(f"line {row['line']}: duplicate contract {row['security']} (also on line {seen[key]})")
        seen[key] = row["line"]
        if not row["qty"]:
            continue
        if row["close_rate"] <= 0:
            raise McxError(f"line {row['line']}: open position {row['security']} without a Close Rate")
        if row["underlying"] not in MULTIPLIERS:
            unknown.add(row["underlying"])
    # A commodity new to MULTIPLIERS takes the multiplier its open rows prove: Close Value / (Qty x Close Rate).
    for underlying in sorted(unknown):
        found = lot_from_rows([(r["qty"], r["close_rate"], r["close_value"]) for r in rows
                               if r["underlying"] == underlying and r["qty"]], ROW_TOLERANCE)
        if found is None:
            raise McxError(f"new MCX commodity {underlying}: its rows do not give one Close Value / (Unrealised Qty "
                           "x Close Rate); the report cannot be checked.")
        multipliers[underlying] = found
    for row in rows:
        if not row["qty"]:
            continue
        expected = row["qty"] * row["close_rate"] * Decimal(multipliers[row["underlying"]])
        if abs(expected - row["close_value"]) > ROW_TOLERANCE:
            raise McxError(
                f"line {row['line']}: {row['security']} Close Value {row['close_value']} is not "
                f"Unrealised Qty x Close Rate x {multipliers[row['underlying']]} ({expected}); "
                f"the multiplier for {row['underlying']} may have changed.")

    # Printed values are rounded to 2 decimals, so allow half a paisa per row on the sums.
    tolerance = max(Decimal("0.05"), Decimal("0.005") * len(rows))
    for field in TOTAL_FIELDS:
        parsed = sum(row[field] for row in rows)
        if abs(parsed - totals[field]) > tolerance:
            raise McxError(f"rows do not add up to the report TOTALS for {field}: rows {parsed}, report {totals[field]}.")
    if client is None:
        client = rows[0]["client_code"] or None
    return {"as_of": as_of, "date_from": date_from, "client": client, "rows": rows, "totals": totals,
            "multipliers": {u: multipliers[u] for u in unknown}}


def to_positions(report, source_file=None):
    """Open positions (non-zero Unrealised Qty) as documents for ``mcx_carry_forward``."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    positions = []
    for row in report["rows"]:
        if not row["qty"]:
            continue
        multiplier = Decimal(_report_multiplier(report, row["underlying"]))
        qty = int(row["qty"]) if row["qty"] == row["qty"].to_integral_value() else float(row["qty"])
        symbol = _symbol(row["underlying"], row["expiry"], row["instrument_name"])
        cost = row["unrealised_buy_value"] if row["qty"] > 0 else row["unrealised_sell_value"]
        doc = {
            "exchange": EXCHANGE,
            "symbol": symbol,
            "security": row["security"],
            "expiry": row["expiry"],
            "strike": row["strike"],
            "option_type": row["option_type"],
            "instrument_name": row["instrument_name"],
            "underlying": row["underlying"],
            "as_of": report["as_of"],
            "qty": qty,
            "multiplier": float(multiplier),
            "price": float(row["close_rate"]),
            "value": float(abs(row["qty"]) * row["close_rate"] * multiplier),
            # The broker's average cost of the open quantity (before the C/F resets it to the Close Rate).
            "avg_cost": float(cost / (abs(row["qty"]) * multiplier)),
            "strike_price": float(row["strike_price"]),
            "client": report.get("client"),
            "source_file": source_file,
            "source_line": row["line"],
            "imported_at": now,
        }
        for field in COLUMNS.values():
            if field in row and field not in ("qty", "strike") and isinstance(row[field], Decimal):
                doc[field] = float(row[field])
        doc["_id"] = "|".join([EXCHANGE, symbol, doc["expiry"], str(doc["strike"]), doc["option_type"]])
        positions.append(doc)
    return positions


def _report_multiplier(report, underlying):
    """The R&U multiplier of an underlying: MULTIPLIERS, else the one the report's own rows proved; None if neither."""
    value = MULTIPLIERS.get(underlying)
    return value if value is not None else (report.get("multipliers") or {}).get(underlying)


def _multiplier(underlying):
    value = MULTIPLIERS.get(underlying)
    return float(value) if value is not None else None


def _weekdays_between(first, last):
    """ISO weekdays strictly between two ISO dates."""
    day, end = date.fromisoformat(first) + timedelta(days=1), date.fromisoformat(last)
    out = []
    while day < end:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Daily MCX net position: the broker's "Clientwise Net Position" for MCX
# (e.g. NETPOSS25112026_MCX_B-117.txt), one per trading day after the C/F.
# ---------------------------------------------------------------------------
# Each row is a contract traded that day: Buy / Sale quantity in lots and value
# in rupees, Net Qty, Net Value (= Sale - Buy), AvgRate, ClosRate and MTM. The
# report's MTM is Net Value + Net Qty x ClosRate x lot size, which checks the
# lot size of every row with a net quantity. The lot sizes are in the contract
# master (mcx_contracts.LOT_SIZES); a new commodity's is learned from its rows.
NP_DATES = re.compile(r"From\s*:\s*(\d\d)-(\d\d)-(\d{4})\s*To\s*:?\s*(\d\d)-(\d\d)-(\d{4})", re.IGNORECASE)
NP_CLOSE_DATE = re.compile(r"Closing Rate Date\s*:\s*(\d\d)-(\d\d)-(\d{4})", re.IGNORECASE)
NP_EXCHANGE = re.compile(r"Exchange\s*:\s*([A-Z]+)")
NP_CLIENT = re.compile(r"^([A-Z0-9]+)\s+([A-Z0-9]+)\s+Total Margin")
NP_TOTAL = re.compile(r"^Client Total\s+(.*)$")
NP_OPTION = {"FF": "FX", "CE": "CE", "PE": "PE"}
NP_SORT_FIELDS = {
    "contract": ["underlying", "option_type", "expiry_date", "strike"],
    "buy_qty": ["buy_qty"], "buy_value": ["buy_value"], "sell_qty": ["sell_qty"], "sell_value": ["sell_value"],
    "net_qty": ["net_qty"], "net_value": ["net_value"], "close_rate": ["close_rate"], "mtm": ["mtm"],
    "line": ["source_line"],
}


def _np_lines(content, filename):
    """The report as lines of whitespace-separated tokens: the .txt as printed, or a sheet / CSV
    with the same columns (each row's cells joined)."""
    if content[:2] == b"PK" or content[:4] == b"\xd0\xcf\x11\xe0" or (filename or "").lower().endswith(".csv"):
        return [" ".join(c for c in row if c) for row in _cells(content, filename)]
    return content.decode("utf-8-sig", errors="replace").splitlines()


def _np_number(text, line, column):
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise McxError(f"line {line}: unreadable {column} {text!r}") from exc


def is_net_position(content, filename=None):
    """True for an MCX Clientwise Net Position (fixed-width text), False for anything else."""
    try:
        return bool(re.search(r"Exch\s+Symbol\s+OPTYPE", "\n".join(_np_lines(content, filename)[:60])))
    except Exception:  # not readable as text / sheet: the R&U parser reports the problem
        return False


def parse_net_position(content, filename=None, as_of_hint=None):
    """Parse and verify one day's MCX Clientwise Net Position report (or HKKR's MCX net position .xlsx)."""
    if isinstance(content, (bytes, bytearray)) and content[:2] == b"PK" and hkkr_layout(content):
        try:
            return parse_hkkr_mcx(content, check_lot_sizes, as_of_hint)
        except HkkrError as exc:
            raise McxError(str(exc)) from exc
    lines = _np_lines(content, filename)
    joined = "\n".join(lines)
    if not re.search(r"Exch\s+Symbol\s+OPTYPE", joined):
        if "Unrealised Qty" in joined or "Security Name" in joined:
            raise McxError("this is the MCX Realised & Unrealised report (that is the C/F file). Upload the "
                           "day's MCX Clientwise Net Position, e.g. NETPOSS25112026_MCX_B-117.txt.")
        raise McxError("column header (Exch Symbol OPTYPE STK Expiry Date Buy Qty ...) not found; is this the "
                       "MCX Clientwise Net Position report?")
    found = NP_DATES.search(joined)
    if found:
        start, end = _dmy_iso(*found.groups()[:3]), _dmy_iso(*found.groups()[3:])
        if start != end:
            raise McxError(f"the report covers {start} to {end}; upload one single-day report per trading day.")
        as_of = start
    else:
        name = re.search(r"(\d\d)(\d\d)(20\d\d)", filename or "")  # NETPOSS25112026_MCX_...
        as_of = _dmy_iso(*name.groups()) if name else as_of_hint
    if not as_of:
        raise McxError("report date not found in the file. Pick the report date and upload again.")
    if as_of_hint and as_of_hint != as_of:
        raise McxError(f"the file is for {as_of}, but {as_of_hint} was chosen.")
    close_date = NP_CLOSE_DATE.search(joined)
    if close_date and _dmy_iso(*close_date.groups()) != as_of:
        raise McxError(f"Closing Rate Date {_dmy_iso(*close_date.groups())} is not the report date {as_of}.")
    exchange = NP_EXCHANGE.search(joined)
    if exchange and exchange.group(1) != EXCHANGE:
        raise McxError(f"this is the {exchange.group(1)} net position; upload it under NSE / BSE, not MCX.")

    rows, totals, client, seen = [], None, None, {}
    for number, line in enumerate(lines, start=1):
        text = line.strip()
        if client is None and NP_CLIENT.match(text):
            client = " / ".join(NP_CLIENT.match(text).groups())
        total = NP_TOTAL.match(text)
        if total:
            tokens = total.group(1).split()
            if len(tokens) < 7:
                raise McxError(f"line {number}: Client Total row is incomplete")
            names = ("buy_qty", "buy_value", "sell_qty", "sell_value", "net_qty", "net_value", "mtm")
            totals = {n: _np_number(t, number, n) for n, t in zip(names, tokens[:7])}
            continue
        tokens = text.split()
        if not tokens or tokens[0] != EXCHANGE or len(tokens) < 14:
            continue
        _, underlying, opt, strike, expiry, *numbers = tokens[:14]
        names = ("buy_qty", "buy_value", "sell_qty", "sell_value", "net_qty", "net_value", "avg_rate",
                 "close_rate", "mtm")
        values = {n: _np_number(t, number, n) for n, t in zip(names, numbers)}
        if opt not in NP_OPTION:
            raise McxError(f"line {number}: unknown option type {opt!r}")
        if not re.fullmatch(r"[A-Z0-9]+", underlying):
            raise McxError(f"line {number}: unreadable MCX commodity {underlying!r}")
        try:
            day_, month, year = re.split(r"[-/.]", expiry)
            expiry_text = f"{int(day_):02d} {MONTHS[int(month) - 1]} {int(year)}"
        except (ValueError, IndexError) as exc:
            raise McxError(f"line {number}: unreadable Expiry Date {expiry!r}") from exc
        option_type = NP_OPTION[opt]
        tolerance = ROW_TOLERANCE
        if values["buy_qty"] - values["sell_qty"] != values["net_qty"]:
            raise McxError(f"line {number}: Buy Qty - Sale Qty does not equal Net Qty")
        if abs(values["sell_value"] - values["buy_value"] - values["net_value"]) > tolerance:
            raise McxError(f"line {number}: Sale Value - Buy Value does not equal Net Value")
        if values["net_qty"] and values["close_rate"] <= 0:
            raise McxError(f"line {number}: open position without a ClosRate")
        key = (underlying, expiry_text, str(_strike(strike if option_type != "FX" else "")), option_type)
        if key in seen:
            raise McxError(f"line {number}: duplicate contract (also on line {seen[key]})")
        seen[key] = number
        rows.append({"line": number, "underlying": underlying, "option_type": option_type, "expiry": expiry_text,
                     "strike": _strike(strike if option_type != "FX" else ""),
                     "strike_price": _np_number(strike, number, "STK"),
                     "instrument_name": "FUTCOM" if option_type == "FX" else "OPTFUT", **values})
    if not rows:
        raise McxError("no MCX contract rows found in the report.")
    learned, pending = check_lot_sizes(rows, "mtm", "MTM")
    if totals is None:
        raise McxError("Client Total row not found; the file may be incomplete.")
    for name, total in totals.items():
        parsed = sum(r[name] for r in rows)
        if abs(parsed - total) > max(ROW_TOLERANCE, Decimal("0.005") * len(rows)):
            raise McxError(f"rows do not add up to the report's Client Total {name}: rows {parsed}, report {total}.")
    charges = {}
    for label, field in (("Stampduty", "stamp_duty"), ("Brok", "brokerage"), ("Stax", "service_tax"),
                         ("Net Amount", "net_amount"), ("Turnover", "turnover")):
        hit = re.search(rf"{label}\s*:?\s*(-?[\d,]+\.?\d*)", joined)
        if hit:
            charges[field] = float(hit.group(1).replace(",", ""))
    return {"as_of": as_of, "client": client, "rows": rows, "totals": totals, "charges": charges,
            "learned_lot_sizes": learned, "pending_lot_sizes": pending}


def check_lot_sizes(rows, pnl_field, pnl_label, error=None):
    """Give every row its ``lot_size`` and check it against the row's own MTM (Net Value + Net Qty x close x lot).

    A commodity missing from ``LOT_SIZES`` takes the lot size its open rows prove (``lot_from_rows``);
    returned as ``learned`` ({underlying: lot}) for the caller to store. One with no open row is left
    without a lot size (``pending``: its squared-off P&L does not depend on it). A known lot size that
    the file contradicts stops the import: MCX may have changed it."""
    error = error or McxError
    by_underlying = {}
    for row in rows:
        by_underlying.setdefault(row["underlying"], []).append(row)
    learned, pending = {}, []
    for underlying, group in sorted(by_underlying.items()):
        # A cumulative report (e.g. the C/F date's net position since inception) gives options an MTM of the
        # Net Value alone (premium paid / received); the single-day report includes Net Qty x ClosRate.
        for row in group:
            row["_premium_only"] = (row["option_type"] != "FX" and
                                    abs(row[pnl_field] - row["net_value"]) <= ROW_TOLERANCE)
        lot = LOT_SIZES.get(underlying)
        if lot is None:
            lot = lot_from_rows([(r["net_qty"], r["close_rate"], r[pnl_field] - r["net_value"])
                                 for r in group if not r["_premium_only"]])
            if lot is None:
                if any(r["net_qty"] for r in group if not r["_premium_only"]):
                    first = next(r for r in group if r["net_qty"])
                    raise error(f"line {first['line']}: the {pnl_label} of the new MCX commodity {underlying} does "
                                "not give one lot size on all its rows; set its lot size under MCX > Lot sizes.")
                pending.append(underlying)
            else:
                learned[underlying] = lot
        for row in group:
            premium_only = row.pop("_premium_only")
            row["lot_size"] = Decimal(lot) if lot is not None else None
            if lot is None or premium_only:
                continue
            lot_d = Decimal(lot)
            expected = row["net_value"] + row["net_qty"] * row["close_rate"] * lot_d
            if abs(expected - row[pnl_field]) > max(ROW_TOLERANCE, abs(row["net_qty"]) * lot_d * Decimal("0.005")):
                shown = lot_from_rows([(row["net_qty"], row["close_rate"], row[pnl_field] - row["net_value"])])
                raise error(f"line {row['line']}: {pnl_label} of {underlying} does not match lot size {lot}"
                            + (f" (the file shows {shown})" if shown else "")
                            + "; if MCX changed the lot size, update it under MCX > Lot sizes.")
    return learned, pending


def _float_or_none(value):
    return float(value) if value is not None else None


def _store_learned(contracts, report, source_file):
    """Store the lot sizes a file proved for new commodities; {underlying: lot} as stored."""
    learned = report.get("learned_lot_sizes") or {}
    if contracts and learned:
        learned = contracts.learn(learned, "NET_POSITION", source_file)
    return {k: _float(v) for k, v in learned.items()}


def _dmy_iso(day, month, year):
    return f"{year}-{month}-{day}"


def _float(value):
    value = float(value)
    return int(value) if value.is_integer() else value


class McxDailyStore:
    """One MCX Clientwise Net Position per trading day after the C/F, stored like the NSE / BSE
    ``net_positions`` rows (Buy / Sale in lots), in its own collection ``mcx_net_positions``."""

    def __init__(self, db, carry_forward, contracts=None):
        self.collection = db["mcx_net_positions"]
        self.files = db["mcx_net_position_files"]
        self.carry_forward = carry_forward
        self.contracts = contracts

    def ensure_indexes(self):
        self.collection.create_index([("trade_date", ASCENDING), ("source_line", ASCENDING)], name="ix_mcx_np_date_line")

    def import_report(self, content, source_file=None, as_of=None):
        if self.contracts:
            self.contracts.load()
        report = parse_net_position(content, source_file, as_of)
        day = report["as_of"]
        cf_date = self.carry_forward.cutoffs().get(EXCHANGE)
        if not cf_date:
            raise McxError("import the MCX Carry Forward first; the daily trades start from it.")
        if day <= cf_date:
            raise McxError(f"{day} is on or before the MCX C/F date {cf_date}; the C/F already covers it.")
        loaded = set(self.collection.distinct("trade_date"))
        earlier = sorted(d for d in loaded if cf_date < d < day)
        previous = earlier[-1] if earlier else cf_date
        missing = [d for d in _weekdays_between(previous, day) if d not in loaded]

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        docs = []
        for row in report["rows"]:
            symbol = _symbol(row["underlying"], row["expiry"], row["instrument_name"])
            doc = {
                "_id": "|".join([day, EXCHANGE, symbol, row["expiry"], str(row["strike"]), row["option_type"]]),
                "exchange": EXCHANGE, "symbol": symbol, "expiry": row["expiry"], "strike": row["strike"],
                "option_type": row["option_type"], "trade_date": day, "expiry_date": _expiry_iso(row["expiry"]),
                "instrument_name": row["instrument_name"], "underlying": row["underlying"],
                "report_exchange": EXCHANGE, "client": report["client"],
                "source_file": source_file, "source_line": row["line"], "imported_at": now,
            }
            for field in ("buy_qty", "buy_value", "sell_qty", "sell_value", "net_qty", "net_value", "avg_rate",
                          "close_rate", "mtm", "strike_price", "lot_size"):
                doc[field] = _float(row[field]) if row[field] is not None else None
            docs.append(doc)
        learned = _store_learned(self.contracts, report, source_file)
        self.collection.delete_many({"trade_date": day})
        self.collection.insert_many(docs, ordered=True)
        self._fill_pending_lots()
        totals = {k: _float(v) for k, v in report["totals"].items()}
        self.files.replace_one({"_id": day}, {"_id": day, "source_file": source_file, "client": report["client"],
                                              "totals": totals, "charges": report["charges"], "imported_at": now},
                               upsert=True)
        return {"date": day, "client": report["client"], "contracts": len(docs),
                "open_positions": sum(1 for d in docs if d["net_qty"]), "previous": previous,
                "missing_days": missing, "totals": totals, "charges": report["charges"],
                "new_lot_sizes": learned, "lot_size_pending": report.get("pending_lot_sizes") or []}

    def _fill_pending_lots(self):
        """Rows imported without a lot size (a new commodity seen only squared off) take it once it is known."""
        for underlying in self.collection.distinct("underlying", {"lot_size": None}):
            lot = LOT_SIZES.get(underlying)
            if lot is not None:
                self.collection.update_many({"underlying": underlying, "lot_size": None},
                                            {"$set": {"lot_size": _float(lot)}})

    def days(self):
        """Imported days, with the day's other uploads: ``bhavcopy`` (the MCX bhavcopy of that day is in),
        ``expiry_day`` (an option in that day's net position expires that day) and ``expiry_file`` (that
        day's exchange trade file has been loaded, needed for the expiry close-outs / devolvements)."""
        db = self.collection.database
        bhavcopy = set(db["mcx_bhavcopy_files"].distinct("_id"))
        expiry_days = set(self.collection.distinct("trade_date", {
            "instrument_name": {"$regex": "^OPT"}, "$expr": {"$eq": ["$expiry_date", "$trade_date"]}}))
        expiry_files = (set(db[TRADE_FILE_COLLECTION].distinct("_id")) | set(db[TRADEBOOK_COLLECTION].distinct("trade_date"))
                        | set(db[CLOSEOUT_COLLECTION].distinct("trade_date"))
                        | set(db[DEVOLVE_COLLECTION].distinct("date", {"source": {"$in": ["TRADE_FILE", "TRADEBOOK"]}})))
        return [{"date": r["_id"], "contracts": r["n"], "exchange": EXCHANGE, "bhavcopy": r["_id"] in bhavcopy,
                 "expiry_day": r["_id"] in expiry_days, "expiry_file": r["_id"] in expiry_files}
                for r in self.collection.aggregate([
                    {"$group": {"_id": "$trade_date", "n": {"$sum": 1}}}, {"$sort": {"_id": -1}}])]

    def rows(self, day, search="", sort="line", order="asc", limit=100, skip=0):
        """The day's rows as in the broker report (same shape as the NSE / BSE net position rows)."""
        query = {"trade_date": day}
        search = str(search or "").strip()
        if search:
            pattern = re.escape(search)
            query["$or"] = [{field: {"$regex": pattern, "$options": "i"}}
                            for field in ("symbol", "underlying", "instrument_name", "expiry", "option_type")]
            query["$or"].append({"$expr": {"$regexMatch": {
                "input": {"$toString": "$strike"}, "regex": pattern, "options": "i"}}})
        direction = 1 if order == "asc" else -1
        spec = [(name, direction) for name in NP_SORT_FIELDS.get(sort, NP_SORT_FIELDS["line"])] + [("_id", 1)]
        total = self.collection.count_documents(query)
        totals = next(iter(self.collection.aggregate([
            {"$match": query},
            {"$group": {"_id": None, **{f: {"$sum": f"${f}"} for f in (
                "buy_qty", "buy_value", "sell_qty", "sell_value", "net_qty", "net_value", "mtm")}}},
        ])), {})
        totals.pop("_id", None)
        docs = list(self.collection.find(query, {"imported_at": 0}).sort(spec).skip(skip).limit(limit))
        file = self.files.find_one({"_id": day}, {"_id": 0, "imported_at": 0}) or {}
        return {"exchange": EXCHANGE, "date": day, "total": total, "rows": docs,
                "totals": {k: _float(round(v or 0, 2)) for k, v in totals.items()}, "charges": file.get("charges")}


POSITION_SORT_FIELDS = {
    "contract": [("underlying", ASCENDING), ("expiry_sort", ASCENDING), ("option_type", ASCENDING), ("strike", ASCENDING)],
    "qty": [("qty", ASCENDING)], "close_rate": [("close_rate", ASCENDING)], "value": [("value", ASCENDING)],
    "unrealised_closing_pnl": [("unrealised_closing_pnl", ASCENDING)],
}


class McxCarryForwardStore(CarryForwardStore):
    """The MCX C/F, in its own collection (same shape as the NSE / BSE ``carry_forward``)."""

    def __init__(self, db, contracts=None):
        self.collection = db["mcx_carry_forward"]
        self.contracts = contracts

    def import_report(self, content, source_file=None, as_of=None):
        if self.contracts:
            self.contracts.load()
        if is_net_position(content, source_file):  # the C/F date's Clientwise Net Position (as for NSE / BSE)
            return self._import_net_position(content, source_file, as_of)
        if is_hkkr_statement(content):  # HKKR's C/F: its MCX "Arbitrager Statement"
            return self._import_hkkr_statement(content, source_file)
        report = parse_report(content, source_file, as_of)
        positions = to_positions(report, source_file)
        for doc in positions:  # "04 DEC 2026" -> sortable "2026-12-04"
            day, month, year = doc["expiry"].split()
            doc["expiry_sort"] = f"{year}-{MONTHS.index(month) + 1:02d}-{day}"
        self.replace(positions, {EXCHANGE})
        futures = sum(1 for p in positions if p["option_type"] == "FX")
        return {
            "as_of": report["as_of"],
            "date_from": report["date_from"],
            "client": report["client"],
            "rows": len(report["rows"]),
            "open_positions": len(positions),
            "futures": futures,
            "options": len(positions) - futures,
            "by_exchange": {EXCHANGE: len(positions)},
            "totals_verified": {k: float(v) for k, v in report["totals"].items()},
        }

    def _import_net_position(self, content, source_file, as_of):
        """C/F = the C/F date's MCX Clientwise Net Position: each non-zero Net Qty (lots) is an open
        position at that day's ClosRate, as the NSE / BSE C/F. Contracts expiring on the C/F date
        itself are settled that day and are not carried."""
        report = parse_net_position(content, source_file, as_of)
        return self._store_open_rows(report, source_file, "Clientwise Net Position")

    def _import_hkkr_statement(self, content, source_file):
        """HKKR's MCX C/F (hkkr.parse_hkkr_statement): the positions brought forward into the statement day,
        carried at the previous close (Avg Rate); the C/F date is the day before the statement day."""
        try:
            report = parse_hkkr_statement(content, check_lot_sizes)
        except HkkrError as exc:
            raise McxError(str(exc)) from exc
        if report["exchanges"] != [EXCHANGE]:
            raise McxError(f"this is the HKKR {' / '.join(report['exchanges'])} statement; upload it as the NSE / BSE C/F.")
        result = self._store_open_rows(report, source_file, "HKKR Arbitrager Statement")
        by_line = {row["line"]: row for row in report["rows"]}
        updates = []
        for doc in self.collection.find({"exchange": EXCHANGE}, {"source_line": 1}):
            row = by_line[doc["source_line"]]
            updates.append(UpdateOne({"_id": doc["_id"]}, {"$set": {
                "statement_date": report["statement_date"], "statement_close": float(row["statement_close"]),
                "statement_pnl": float(row["statement_pnl"])}}))
        if updates:
            self.collection.bulk_write(updates, ordered=False)
        result["statement_date"] = report["statement_date"]
        result["statement_pnl"] = round(float(sum(r["statement_pnl"] for r in report["rows"])), 2)
        return result

    def _store_open_rows(self, report, source_file, fmt):
        day = report["as_of"]
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        positions, expired = [], 0
        for row in report["rows"]:
            if not row["net_qty"]:
                continue
            if _expiry_iso(row["expiry"]) <= day:
                expired += 1
                continue
            lot = row["lot_size"]
            if lot is None:
                raise McxError(f"line {row['line']}: open {row['underlying']} position, but its lot size is not known "
                               "and this report does not show it; set it under MCX > Lot sizes and upload again.")
            symbol = _symbol(row["underlying"], row["expiry"], row["instrument_name"])
            dd, mon, yyyy = row["expiry"].split()
            doc = {
                "exchange": EXCHANGE, "symbol": symbol,
                "security": f"{row['instrument_name']}{row['underlying']}{dd}{mon}{yyyy}",
                "expiry": row["expiry"], "expiry_sort": _expiry_iso(row["expiry"]),
                "strike": row["strike"], "option_type": row["option_type"],
                "instrument_name": row["instrument_name"], "underlying": row["underlying"],
                "as_of": day, "qty": int(row["net_qty"]), "multiplier": float(lot),
                "price": float(row["close_rate"]),
                "value": float(abs(row["net_qty"]) * row["close_rate"] * lot),
                "avg_cost": float(row["avg_rate"]), "close_rate": float(row["close_rate"]),
                "strike_price": float(row["strike_price"]),
                "buy_qty": _float(row["buy_qty"]), "buy_value": float(row["buy_value"]),
                "sell_qty": _float(row["sell_qty"]), "sell_value": float(row["sell_value"]),
                "net_value": float(row["net_value"]), "mtm": float(row["mtm"]),
                "client": report["client"], "source_file": source_file, "source_line": row["line"],
                "imported_at": now,
            }
            doc["_id"] = "|".join([EXCHANGE, symbol, doc["expiry"], str(doc["strike"]), doc["option_type"]])
            positions.append(doc)
        if not positions:
            raise McxError(f"no open MCX position (non-zero Net Qty) in the {day} net position.")
        _store_learned(self.contracts, report, source_file)
        self.replace(positions, {EXCHANGE})
        futures = sum(1 for p in positions if p["option_type"] == "FX")
        return {
            "as_of": day, "date_from": day, "client": report["client"], "rows": len(report["rows"]),
            "open_positions": len(positions), "futures": futures, "options": len(positions) - futures,
            "expired_on_cf_date": expired, "format": fmt,
            "by_exchange": {EXCHANGE: len(positions)},
            "totals_verified": {k: float(v) for k, v in report["totals"].items()},
        }

    def rows(self, search="", sort="contract", order="asc"):
        query = {}
        if search:
            pattern = re.escape(search.strip())
            query = {"$or": [{"security": {"$regex": pattern, "$options": "i"}},
                             {"option_type": {"$regex": f"^{pattern}$", "$options": "i"}},
                             {"strike_price": float(search)} if re.fullmatch(r"\d+(\.\d+)?", search.strip()) else
                             {"underlying": {"$regex": pattern, "$options": "i"}}]}
        direction = 1 if order == "asc" else -1
        keys = [(field, direction) for field, _ in POSITION_SORT_FIELDS.get(sort, POSITION_SORT_FIELDS["contract"])]
        docs = list(self.collection.find(query, {"_id": 0, "imported_at": 0}).sort(keys))
        totals = {field: sum(d.get(field) or 0 for d in docs)
                  for field in ("value", "unrealised_closing_pnl", "unrealised_pnl")}
        return {"total": len(docs), "rows": docs, "totals": totals}


# ---------------------------------------------------------------------------
# NSE / BSE engine for MCX
# ---------------------------------------------------------------------------
# The Backoffice engine (broker method: day-lots FIFO, C/F at Close Rate, expiry
# settlement) needs each day's Buy / Sell quantity and value per contract: that is
# the daily MCX Clientwise Net Position. Quantities are given to the engine in
# price units (lots x lot size; the C/F: Unrealised Qty x multiplier), so that
# value = qty x price as for NSE / BSE.
IDENTITY = ("symbol", "expiry", "strike", "option_type", "instrument_name", "underlying", "security")


CF_COST_COLLECTION = "mcx_cf_costs"


class McxCfCostStore:
    """The broker's original cost of the MCX C/F, from the R&U report of the C/F date (Unrealised Buy / Sell
    Value of each open contract). With it the C/F is carried at cost, as in the broker's R&U, so Realised and
    Unrealised split as the broker's; without it (or where the quantity differs from the C/F) at the Close Rate."""

    def __init__(self, db, cf_store):
        self.collection = db[CF_COST_COLLECTION]
        self.cf_store = cf_store

    def ensure_indexes(self):
        self.collection.create_index([("as_of", ASCENDING)], name="ix_mcx_cf_cost_as_of")

    def import_report(self, content, source_file=None):
        report = parse_report(content, source_file)
        cf_date = self.cf_store.cutoffs().get(EXCHANGE)
        if not cf_date:
            raise McxError("import the MCX C/F first; the R&U report only adds the cost of its positions.")
        if report["as_of"] != cf_date or report.get("date_from") not in (None, cf_date):
            raise McxError(f"this R&U report is for {report.get('date_from')} to {report['as_of']}; "
                           f"the cost needs the single-day R&U of the C/F date {cf_date}.")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        docs = [{"_id": p["_id"], "as_of": cf_date, "qty": p["qty"], "multiplier": p["multiplier"],
                 "cost": p["unrealised_buy_value"] if p["qty"] > 0 else p["unrealised_sell_value"],
                 "close_rate": p["price"], "unrealised_closing_pnl": p.get("unrealised_closing_pnl"),
                 "source_file": source_file, "imported_at": now} for p in to_positions(report, source_file)]
        self.collection.delete_many({})
        if docs:
            self.collection.insert_many(docs)
        return {"as_of": cf_date, "contracts": len(docs), "check": self.check()}

    def _usable(self, as_of=None):
        """{_id: cost} of cost rows whose quantity equals the current C/F's."""
        cf = {d["_id"]: d for d in self.cf_store.collection.find({}, {"qty": 1, "multiplier": 1, "as_of": 1})}
        found = {}
        for d in self.collection.find({"as_of": as_of} if as_of else {}):
            position = cf.get(d["_id"])
            if position and position.get("as_of") == d["as_of"] and \
                    abs(_units(position["qty"], position.get("multiplier")) - _units(d["qty"], d.get("multiplier"))) < 1e-6:
                found[d["_id"]] = float(d["cost"])
        return found

    def check(self):
        cf_ids = set(self.cf_store.collection.distinct("_id"))
        usable = self._usable()
        return {"cf_positions": len(cf_ids), "with_cost": len(usable),
                "without_cost": sorted(cf_ids - set(usable))[:10]}

    def costs(self, as_of):
        return self._usable(as_of)

    def lots(self, as_of):
        """{_id: [[signed qty in units, price], ...] oldest first} of cost rows that carry their FIFO lots (HKKR's
        C/F cost copied from Motilal, see hkkr_costs); the R&U cost rows have none (one lot at cost)."""
        usable = self._usable(as_of)
        return {d["_id"]: [list(lot) for lot in d["lots"]]
                for d in self.collection.find({"as_of": as_of, "lots": {"$exists": True}}) if d["_id"] in usable}

    def summary(self):
        return None


def _units(qty, multiplier):
    return float(qty) * float(multiplier or 1)


def _expiry_iso(expiry):
    day, month, year = expiry.split()
    return f"{year}-{MONTHS.index(month) + 1:02d}-{day}"


# Old MCX layout (Symbol, Expiry Date, ..., Close) and the UDiFF one (Bhavcopy_MCX_CO_0_0_0_YYYYMMDD_F_0000.csv:
# TckrSymb, XpryDt, StrkPric, OptnTp, ClsPric, ...). ClsPric is the broker's Close Rate (checked on all 366
# contracts of the 02-11-2026 R&U report); SttlmPric differs for illiquid options.
BHAV_ALIASES = {
    "symbol": ("symbol", "commodity", "underlying", "tckrsymb"),
    "expiry": ("expiry date", "expiry", "expirydate", "xprydt"),
    "option_type": ("option type", "optiontype", "opt type", "optntp"),
    "strike": ("strike price", "strikeprice", "strike", "strkpric"),
    "close": ("close", "close price", "closing price", "clspric", "settlement price", "settle price"),
    "instrument": ("instrument name", "instrumentname", "instrument", "fininstrmtp"),
    "date": ("date", "trade date", "tradedate", "traddt"),
    # UDiFF only: traded lots, turnover in rupees and the day's range give each commodity's lot size.
    "lots": ("ttltradgvol",), "turnover": ("ttltrfval",), "low": ("lwpric",), "high": ("hghpric",),
}
# UDiFF FinInstrmTp -> instrument name (only the FUT/OPT prefix matters for the symbol).
UDIFF_INSTRUMENTS = {"COF": "FUTCOM", "IDF": "FUTIDX", "FUO": "OPTFUT", "IDO": "OPTIDX"}
BHAV_DATE_FORMATS = ("%d%b%Y", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%y", "%d%b%y")


def _bhav_date(text):
    """'05DEC2026', '05-Dec-2026', '05/12/2026', '2026-12-05', '05 DEC 2026' -> '2026-12-05'."""
    text = str(text).strip().replace(",", "")
    for pattern in BHAV_DATE_FORMATS:
        try:
            return datetime.strptime(text.title() if "%b" in pattern else text, pattern).date().isoformat()
        except ValueError:
            continue
    raise McxError(f"unreadable date {text!r} in the MCX bhavcopy")


def parse_mcx_bhavcopy(content, filename=None):
    """MCX bhavcopy CSV (mcxindia.com > Market Data > Bhavcopy) -> the day's Close of every contract
    ("closes") and the settlement rows of contracts expiring that day ("rows")."""
    lines = _cells(content, filename)
    header_at = None
    for index, cells in enumerate(lines):
        names = {c.strip().lower() for c in cells}
        if (("symbol" in names and any("expiry" in n for n in names) and any("close" in n for n in names))
                or {"tckrsymb", "xprydt", "clspric"} <= names):
            header_at = index
            break
    if header_at is None:
        raise McxError("MCX bhavcopy header (Symbol, Expiry Date, ..., Close) not found.")
    names = [c.strip().lower() for c in lines[header_at]]
    col = {}
    for field, aliases in BHAV_ALIASES.items():
        for alias in aliases:
            if alias in names:
                col[field] = names.index(alias)
                break
    missing = [f for f in ("symbol", "expiry", "close") if f not in col]
    if missing:
        raise McxError(f"MCX bhavcopy columns missing: {', '.join(missing)}")

    def get(cells, field):
        return cells[col[field]].strip() if field in col and col[field] < len(cells) else ""

    rows, day, lot_bounds = [], None, {}
    for cells in lines[header_at + 1:]:
        if not get(cells, "symbol") or not get(cells, "expiry"):
            continue
        try:  # futures traded that day: value / (lots x high) <= lot size <= value / (lots x low)
            lots, turnover = float(get(cells, "lots") or 0), float(get(cells, "turnover") or 0)
            low, high = float(get(cells, "low") or 0), float(get(cells, "high") or 0)
        except ValueError:
            lots = 0
        if lots > 0 and turnover > 0 and 0 < low <= high and get(cells, "instrument").upper() in ("COF", "IDF"):
            lot_bounds.setdefault(get(cells, "symbol").upper(), []).append(
                (turnover / (lots * high), turnover / (lots * low)))
        if get(cells, "date") and day is None:
            day = _bhav_date(get(cells, "date"))
        option = get(cells, "option_type").upper()
        option = option if option in ("CE", "PE") else "FX"
        instrument = get(cells, "instrument").upper()
        instrument = UDIFF_INSTRUMENTS.get(instrument, instrument) or ("OPTFUT" if option != "FX" else "FUTCOM")
        try:
            close = float(get(cells, "close").replace(",", "") or 0)
            strike = _strike(get(cells, "strike").replace(",", "") if option != "FX" else "")
        except (ValueError, InvalidOperation):
            continue
        rows.append({"underlying": get(cells, "symbol").upper(), "instrument_name": instrument, "option_type": option,
                     "strike": strike, "expiry_iso": _bhav_date(get(cells, "expiry")), "close": close})
    if not rows:
        raise McxError("no contract rows found in the MCX bhavcopy.")
    if day is None:
        found = FILE_DATE.search(filename or "")
        if found:
            d, m, y = found.groups()
            day = f"{y}-{m}-{d}"
        else:
            found = re.search(r"(20\d\d)(\d\d)(\d\d)", filename or "")
            if not found:
                raise McxError("bhavcopy date not found (no Date column and no date in the file name).")
            day = "-".join(found.groups())
    live = [r for r in rows if r["expiry_iso"] >= day and r["close"] > 0]
    seen = set()
    for r in live:  # checked before anything is stored: a duplicate would fail half-way through the import
        key = (r["underlying"], r["instrument_name"], r["expiry_iso"], str(r["strike"]), r["option_type"])
        if key in seen:
            raise McxError(f"the MCX bhavcopy lists {' '.join(key)} twice; the file may be two days joined.")
        seen.add(key)
    return {"date": day, "rows": [r for r in live if r["expiry_iso"] == day], "closes": live, "contracts": len(rows),
            "lot_bounds": lot_bounds}


RU_COLLECTION = "mcx_ru_closes"
BHAV_CLOSE_COLLECTION = "mcx_bhav_closes"


class McxSettlementStore:
    """Expiry-day settlement prices for the engine: an uploaded MCX bhavcopy, else the broker's expiry-day Close Rate."""

    def __init__(self, db, contracts=None):
        self.db = db
        self.contracts = contracts
        self.settlements = db["mcx_settlements"]
        self.files = db["mcx_bhavcopy_files"]
        self.closes = db[BHAV_CLOSE_COLLECTION]

    def ensure_indexes(self):
        self.settlements.create_index([("date", ASCENDING), ("source", ASCENDING)], name="ix_mcx_settle_date")
        self.closes.create_index([("date", ASCENDING)], name="ix_mcx_bhav_close_date")

    def import_bhavcopy(self, content, filename=None):
        parsed = parse_mcx_bhavcopy(content, filename)
        day = parsed["date"]
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        docs = []
        for row in parsed["rows"]:
            iso = row["expiry_iso"]
            expiry = f"{iso[8:10]} {MONTHS[int(iso[5:7]) - 1]} {iso[:4]}"
            symbol = _symbol(row["underlying"], expiry, row["instrument_name"])
            docs.append({"_id": "|".join(["BHAVCOPY", symbol, expiry, str(row["strike"]), row["option_type"]]),
                         "exchange": EXCHANGE, "symbol": symbol, "expiry": expiry, "strike": row["strike"],
                         "option_type": row["option_type"], "underlying": row["underlying"], "date": day,
                         "price": row["close"], "source": "BHAVCOPY", "source_file": filename, "imported_at": now})
        self.settlements.delete_many({"source": "BHAVCOPY", "date": day})
        if docs:
            self.settlements.insert_many(docs)
        # The day's Close of every contract: the closing price of the open positions that day.
        close_docs = []
        for row in parsed["closes"]:
            iso = row["expiry_iso"]
            expiry = f"{iso[8:10]} {MONTHS[int(iso[5:7]) - 1]} {iso[:4]}"
            symbol = _symbol(row["underlying"], expiry, row["instrument_name"])
            close_docs.append({"_id": "|".join([day, symbol, expiry, str(row["strike"]), row["option_type"]]),
                               "date": day, "exchange": EXCHANGE, "symbol": symbol, "expiry": expiry,
                               "strike": row["strike"], "option_type": row["option_type"],
                               "instrument_name": row["instrument_name"], "underlying": row["underlying"],
                               "close": row["close"], "source_file": filename, "imported_at": now})
        self.closes.delete_many({"date": day})
        if close_docs:
            self.closes.insert_many(close_docs)
        summary = {"date": day, "contracts": parsed["contracts"], "closes": len(close_docs), "settlements": len(docs),
                   "source_file": filename, "imported_at": now}
        self.files.replace_one({"_id": day}, {"_id": day, **summary}, upsert=True)
        summary.update(self._lot_sizes(parsed["lot_bounds"], filename))
        return summary

    def _lot_sizes(self, lot_bounds, filename):
        """Learn the lot size of commodities new to the contract master from the bhavcopy's turnover, and
        flag a known lot size the day's turnover rules out (MCX may have changed it)."""
        if self.contracts:
            self.contracts.load()
        found, mismatch = {}, {}
        for underlying, bounds in lot_bounds.items():
            known = LOT_SIZES.get(underlying)
            if known is None:
                found[underlying] = lot_from_bhavcopy(bounds)
            elif not (max(b[0] for b in bounds) - 1e-6 <= float(known) <= min(b[1] for b in bounds) + 1e-6):
                mismatch[underlying] = {"lot_size": _float(known), "bhavcopy": lot_from_bhavcopy(bounds)}
        learned = self.contracts.learn(found, "BHAVCOPY", filename) if self.contracts else {}
        return {"new_lot_sizes": {k: _float(v) for k, v in learned.items()},
                "lot_size_unresolved": sorted(u for u, lot in found.items() if lot is None),
                "lot_size_mismatch": mismatch}

    def replace_broker_closes(self, docs):
        self.settlements.delete_many({"source": "BROKER_CLOSE"})
        if docs:
            self.settlements.insert_many(docs)

    def settlement_prices(self, upto=None):
        """{(exchange, symbol, expiry, strike, option_type): (date, price)}. The rebuilt BROKER_CLOSE price
        (broker close first, bhavcopy Close where the broker had none) wins over the bhavcopy's own rows."""
        query = {"date": {"$lte": upto}} if upto else {}
        found = {}
        fields = {"_id": 0, "symbol": 1, "expiry": 1, "strike": 1, "option_type": 1, "date": 1, "price": 1, "source": 1}
        docs = sorted(self.settlements.find(query, fields), key=lambda d: SETTLE_RANK.get(d["source"], 9))
        for d in docs:  # FINAL, then BROKER_CLOSE, then BHAVCOPY
            key = (EXCHANGE, d["symbol"], d["expiry"], normalize_strike(d["strike"]), d["option_type"])
            found.setdefault(key, (d["date"], d["price"]))
        return found

    def set_final_price(self, symbol, price, note=None):
        """The exchange's final settlement price of a futures contract (e.g. a base metal's Due Date Rate),
        used at its expiry before the broker's and the bhavcopy's close. price 0 deletes it."""
        ref = self.db["mcx_net_positions"].find_one({"symbol": symbol}) or self.db["mcx_carry_forward"].find_one(
            {"symbol": symbol})
        if not ref:
            raise McxError(f"unknown MCX contract {symbol}.")
        _id = "|".join(["FINAL", symbol, ref["expiry"]])
        if not price:
            self.settlements.delete_one({"_id": _id})
            return {"symbol": symbol, "deleted": True}
        doc = {"_id": _id, "exchange": EXCHANGE, "symbol": symbol, "expiry": ref["expiry"],
               "strike": ref.get("strike") or 0, "option_type": ref.get("option_type"),
               "underlying": ref["underlying"], "date": _expiry_iso(ref["expiry"]), "price": float(price),
               "source": "FINAL", "source_file": note, "imported_at": datetime.now(timezone.utc).replace(tzinfo=None)}
        self.settlements.replace_one({"_id": _id}, doc, upsert=True)
        return {"symbol": symbol, "date": doc["date"], "price": doc["price"]}

    def final_prices(self):
        return [{k: d.get(k) for k in ("symbol", "expiry", "date", "price", "source_file")}
                for d in self.settlements.find({"source": "FINAL"}).sort("date", ASCENDING)]

    def status(self):
        return list(self.files.find({}, {"_id": 0}).sort("date", -1))




class McxRuCloseStore:
    """Daily MCX Realised & Unrealised reports (e.g. MCX_MOP117_02-11-2026.csv), one per trading day,
    uploaded with that day's net position. Used for the Close Rate of every open contract (the net
    position lists only the contracts traded that day) and to check the open quantities."""

    def __init__(self, db, carry_forward):
        self.collection = db[RU_COLLECTION]
        self.carry_forward = carry_forward

    def ensure_indexes(self):
        self.collection.create_index([("date", ASCENDING)], name="ix_mcx_ru_date")

    def import_report(self, content, source_file=None, as_of=None):
        report = parse_report(content, source_file, as_of)
        day = report["as_of"]
        cf_date = self.carry_forward.cutoffs().get(EXCHANGE)
        if not cf_date:
            raise McxError("import the MCX Carry Forward first.")
        if day <= cf_date:
            raise McxError(f"{day} is on or before the MCX C/F date {cf_date}; upload R&U reports after it.")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        docs = []
        for row in report["rows"]:
            if row["close_rate"] <= 0:
                continue
            symbol = _symbol(row["underlying"], row["expiry"], row["instrument_name"])
            docs.append({
                "_id": "|".join([day, symbol, row["expiry"], str(row["strike"]), row["option_type"]]),
                "date": day, "exchange": EXCHANGE, "symbol": symbol, "security": row["security"],
                "expiry": row["expiry"], "strike": row["strike"], "option_type": row["option_type"],
                "instrument_name": row["instrument_name"], "underlying": row["underlying"],
                "close_rate": float(row["close_rate"]), "qty": _float(row["qty"]),
                "multiplier": _float_or_none(_report_multiplier(report, row["underlying"])),
                "client": report.get("client"), "source_file": source_file, "imported_at": now,
            })
        if not docs:
            raise McxError("no contract with a Close Rate in the report.")
        self.collection.delete_many({"date": day})
        self.collection.insert_many(docs)
        return {"date": day, "date_from": report["date_from"], "client": report.get("client"),
                "contracts": len(docs), "open_positions": sum(1 for d in docs if d["qty"])}

    def days(self):
        return [{"date": r["_id"], "contracts": r["n"], "source_file": r["file"]} for r in self.collection.aggregate([
            {"$group": {"_id": "$date", "n": {"$sum": 1}, "file": {"$first": "$source_file"}}},
            {"$sort": {"_id": -1}}])]

    def check_positions(self, backoffice, day):
        """The engine's open quantities at the day's end vs the broker's Unrealised Qty (price units)."""
        key = lambda d: (d["underlying"], d["expiry"], float(d["strike"] or 0), d["option_type"])
        broker = {key(d): d["qty"] * d["multiplier"] for d in self.collection.find({"date": day}) if d["qty"]}
        filters = ReportFilters(exchange=EXCHANGE)
        rows = backoffice.position_rows(filters, day, "unrealized_pnl", "asc", 100000, 0)["rows"]
        engine = {}
        for row in rows:
            k = key(row)
            engine[k] = engine.get(k, 0) + row["open_qty"] * (1 if row["side"] == "LONG" else -1)
        diffs = []
        for k in sorted(set(broker) | set(engine)):
            if abs(broker.get(k, 0) - engine.get(k, 0)) > 1e-6:
                diffs.append({"contract": " ".join(str(p) for p in k), "broker": broker.get(k, 0),
                              "app": engine.get(k, 0)})
        return {"checked": len(set(broker) | set(engine)), "mismatches": len(diffs), "examples": diffs[:5]}


DEVOLVE_COLLECTION = "mcx_devolvements"
EVENT_KINDS = ("DEVOLVE", "DELIVERY")
# Expiry settlement price sources, best first: the exchange's final settlement price entered by hand (e.g. the
# Due Date Rate of a delivery contract), the broker's close, the bhavcopy.
SETTLE_RANK = {"FINAL": 0, "BROKER_CLOSE": 1, "BHAVCOPY": 2}
# MCX trade-wise file (MCX_B-117_24112026.csv, no header): 0 trade date, 7 FinInstrmTp (COF / FUO),
# 10 symbol, 12 expiry (YYYY-MM-DD), 14 strike, 15 CE / PE, 24 B / S, 25 qty (lots), 27 price.
TRADE_COLS = {"date": 0, "instrument": 7, "symbol": 10, "expiry": 12, "strike": 14, "option_type": 15,
              "side": 24, "qty": 25, "price": 27}


CLOSEOUT_COLLECTION = "mcx_expiry_closeouts"
TRADEBOOK_COLLECTION = "expiry_tradebook"
TRADE_FILE_COLLECTION = "mcx_trade_files"  # one doc per expiry day whose trade file was loaded


def parse_trade_file(content, filename=None):
    """{(underlying, expiry_iso, strike, CE/PE): [buy lots, sell lots, buy value, sell value]} of the option
    trades (value = lots x price, per unit of quotation), and the date."""
    text = content.decode("utf-8-sig", errors="replace") if isinstance(content, bytes) else content
    totals, days = {}, set()
    for cells in csv.reader(io.StringIO(text)):
        if len(cells) <= TRADE_COLS["price"] or not re.match(r"\d{4}-\d\d-\d\d$", cells[0].strip()):
            continue
        days.add(cells[0].strip())
        if cells[TRADE_COLS["instrument"]].strip() != "FUO":
            continue
        key = (cells[TRADE_COLS["symbol"]].strip().upper(), cells[TRADE_COLS["expiry"]].strip(),
               float(cells[TRADE_COLS["strike"]] or 0), cells[TRADE_COLS["option_type"]].strip().upper())
        side = cells[TRADE_COLS["side"]].strip().upper()
        lots = int(float(cells[TRADE_COLS["qty"]] or 0))
        price = float(cells[TRADE_COLS["price"]] or 0)
        pair = totals.setdefault(key, [0, 0, 0.0, 0.0])
        pair[0 if side == "B" else 1] += lots
        pair[2 if side == "B" else 3] += lots * price
    if len(days) != 1:
        raise McxError(f"{filename or 'the file'} is not one day's MCX trade-wise file ({len(days)} trade dates).")
    return days.pop(), totals


class McxDevolveStore:
    """ITM MCX options do not cash-settle: on the option's expiry day they devolve into the underlying
    futures (long CE / short PE -> long futures, short CE / long PE -> short futures) at that day's
    futures settlement price. The daily net position closes the option at intrinsic value but never
    shows the futures leg, which the broker books and carries to the futures' own expiry.

    One doc per (option expiry day, futures contract): buy / sell lots devolved into it. Sources: the
    expiry day's trade-wise file (net position minus exchange trades = the expiry close-out, per
    strike), or lots entered by hand (e.g. from the broker's contract note)."""

    def __init__(self, db):
        self.db = db
        self.collection = db[DEVOLVE_COLLECTION]

    def ensure_indexes(self):
        self.collection.create_index([("date", ASCENDING)], name="ix_mcx_devolve_date")

    def _futures(self, underlying, day, symbol=None):
        """Identity of ``symbol`` if given, else the underlying's nearest futures expiring after ``day``."""
        best = None
        for coll in ("mcx_net_positions", "mcx_carry_forward"):
            query = {"underlying": underlying, "instrument_name": {"$regex": "^FUT"}}
            if symbol:
                query["symbol"] = symbol
            for doc in self.db[coll].find(query):
                expiry = _expiry_iso(doc["expiry"])
                if (expiry >= day if symbol else expiry > day) and (best is None or expiry < best[0]):
                    best = (expiry, {f: doc.get(f) for f in IDENTITY})
        if not best:
            raise McxError(f"no {symbol or underlying} futures expiring on or after {day} in the net positions or the C/F.")
        best[1].update(strike=0, option_type=best[1].get("option_type") or "FX", security=None)
        return best[1]

    def _save(self, day, underlying, buy_lots, sell_lots, source, source_file=None, detail=None, kind="DEVOLVE",
              symbol=None):
        fut = self._futures(underlying, day, symbol)
        doc = {"_id": "|".join([day, fut["symbol"], fut["expiry"], kind]), "date": day, **fut, "exchange": EXCHANGE,
               "kind": kind, "buy_lots": int(buy_lots), "sell_lots": int(sell_lots), "source": source,
               "source_file": source_file, "detail": detail or [],
               "imported_at": datetime.now(timezone.utc).replace(tzinfo=None)}
        self.collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return doc

    def set_entry(self, day, underlying, buy_lots=0, sell_lots=0, kind="DEVOLVE", symbol=None, note=None):
        """Futures lots bought / sold at ``day``'s futures close by an event the net position does not show:
        DEVOLVE (ITM options of that expiry day -> the nearest futures; gross: long CE + short PE are bought,
        short CE + long PE sold) or DELIVERY (an MCX delivery allocation closing part of ``symbol``'s open
        position during its tender period). 0 / 0 deletes the entry."""
        underlying = underlying.strip().upper()
        if underlying not in LOT_SIZES:
            raise McxError(f"unknown MCX underlying {underlying}.")
        if kind not in EVENT_KINDS:
            raise McxError(f"kind must be one of {', '.join(EVENT_KINDS)}.")
        if int(buy_lots) < 0 or int(sell_lots) < 0:
            raise McxError("buy and sell lots must not be negative.")
        if not int(buy_lots) and not int(sell_lots):
            fut = self._futures(underlying, day, symbol)
            self.collection.delete_one({"_id": "|".join([day, fut["symbol"], fut["expiry"], kind])})
            return {"date": day, "underlying": underlying, "kind": kind, "deleted": True}
        doc = self._save(day, underlying, buy_lots, sell_lots, "MANUAL", note, kind=kind, symbol=symbol)
        return {"date": day, "kind": kind, "contract": doc["symbol"], "buy_lots": doc["buy_lots"],
                "sell_lots": doc["sell_lots"]}

    def set_lots(self, day, underlying, lots, note=None):
        """Net devolved lots (+ long futures / - short futures) for an underlying on an option expiry day."""
        lots = int(lots)
        return self.set_entry(day, underlying, max(lots, 0), max(-lots, 0), "DEVOLVE", note=note)

    def import_trade_file(self, content, filename=None, futures_close=None):
        """Expiry close-out per option = that day's net position minus the exchange trades. Only ITM
        options devolve (strike vs the futures close that day, ``futures_close(underlying, day)``)."""
        day, traded = parse_trade_file(content, filename)
        return self._import_traded(day, traded, "TRADE_FILE", filename, futures_close)

    def import_tradebook(self, day, futures_close=None):
        """As ``import_trade_file``, from the day's trades loaded into ``expiry_tradebook``."""
        traded = {}
        for g in self.db[TRADEBOOK_COLLECTION].aggregate([
            {"$match": {"trade_date": day, "instrument_type": "FUO"}},
            {"$group": {"_id": {"s": "$symbol", "e": "$expiry", "k": "$strike", "o": "$option_type", "b": "$side"},
                        "lots": {"$sum": "$lots"}, "value": {"$sum": "$value"}}},
        ], allowDiskUse=True):
            i = g["_id"]
            pair = traded.setdefault((i["s"], i["e"], float(i["k"] or 0), i["o"]), [0, 0, 0.0, 0.0])
            pair[0 if i["b"] == "B" else 1] += g["lots"]
            pair[2 if i["b"] == "B" else 3] += g["value"]
        if not traded and not self.db[TRADEBOOK_COLLECTION].count_documents({"trade_date": day}, limit=1):
            raise McxError(f"no trades of {day} in {TRADEBOOK_COLLECTION}.")
        files = self.db[TRADEBOOK_COLLECTION].distinct("source_file", {"trade_date": day})
        return self._import_traded(day, traded, "TRADEBOOK", ", ".join(files), futures_close)

    def _import_traded(self, day, traded, source, filename, futures_close):
        result = self._apply_traded(day, traded, source, filename, futures_close)
        self.db[TRADE_FILE_COLLECTION].replace_one({"_id": day}, {
            "_id": day, "source": source, "source_file": filename,
            "imported_at": datetime.now(timezone.utc).replace(tzinfo=None)}, upsert=True)
        return result

    def _apply_traded(self, day, traded, source, filename, futures_close):
        rows = list(self.db["mcx_net_positions"].find({"trade_date": day, "instrument_name": {"$regex": "^OPT"},
                                                      "expiry_date": day}))
        if not rows:
            return {"date": day, "devolved": [], "note": "no option expired on this day."}
        per_underlying, closeouts = {}, []
        for row in rows:
            key = (row["underlying"], day, float(row["strike"] or 0), row["option_type"])
            buy_t, sell_t, buy_tv, sell_tv = traded.get(key, (0, 0, 0.0, 0.0))
            close_buy = (row.get("buy_qty") or 0) - buy_t   # lots bought back = short positions closed
            close_sell = (row.get("sell_qty") or 0) - sell_t  # lots sold off = long positions closed
            if close_buy < 0 or close_sell < 0:
                raise McxError(f"{row['symbol']} {row['strike']} {row['option_type']}: the trade file has more "
                               f"trades than the {day} net position; is it the right client / day?")
            if close_buy or close_sell:  # the exchange's close-out (at intrinsic value; 0 if OTM): no charges
                lot = float(row.get("lot_size") or LOT_SIZES.get(row["underlying"]) or 1)
                closeouts.append({
                    "_id": f"{day}|{row['symbol']}|{row['expiry']}|{normalize_strike(row['strike'])}|{row['option_type']}",
                    **{f: row.get(f) for f in IDENTITY}, "exchange": EXCHANGE, "trade_date": day,
                    "buy_lots": close_buy, "sell_lots": close_sell,
                    "buy_value": max((row.get("buy_value") or 0) - buy_tv * lot, 0.0),
                    "sell_value": max((row.get("sell_value") or 0) - sell_tv * lot, 0.0),
                    "source": source, "source_file": filename})
            position = close_sell - close_buy  # option position open at expiry (+ long)
            if not position:
                continue
            fut_close = futures_close(row["underlying"], day) if futures_close else None
            if fut_close is None:
                raise McxError(f"no {row['underlying']} futures close on {day}; upload that day's net position or bhavcopy.")
            strike = float(row["strike"] or 0)
            itm = fut_close > strike if row["option_type"] == "CE" else fut_close < strike
            if not itm:
                continue
            fut_lots = position if row["option_type"] == "CE" else -position
            agg = per_underlying.setdefault(row["underlying"], {"buy": 0, "sell": 0, "detail": []})
            agg["buy" if fut_lots > 0 else "sell"] += abs(fut_lots)
            agg["detail"].append({"strike": strike, "option_type": row["option_type"], "option_lots": position,
                                  "futures_lots": fut_lots})
        self.collection.delete_many({"date": day, "kind": "DEVOLVE"})  # the trade file replaces hand entries
        self.db[CLOSEOUT_COLLECTION].delete_many({"trade_date": day})
        if closeouts:
            self.db[CLOSEOUT_COLLECTION].insert_many(closeouts)
        out = []
        for underlying, agg in sorted(per_underlying.items()):
            doc = self._save(day, underlying, agg["buy"], agg["sell"], source, filename, agg["detail"], "DEVOLVE")
            out.append({"underlying": underlying, "contract": doc["symbol"], "buy_lots": agg["buy"],
                        "sell_lots": agg["sell"], "detail": agg["detail"]})
        return {"date": day, "devolved": out, "closeouts": len(closeouts),
                "closeout_value": round(sum(c["buy_value"] + c["sell_value"] for c in closeouts), 2)}

    def rows(self):
        return [{k: d.get(k) for k in ("date", "kind", "underlying", "symbol", "expiry", "buy_lots", "sell_lots", "price",
                                       "source", "source_file", "detail")}
                for d in self.collection.find().sort([("date", ASCENDING), ("symbol", ASCENDING)])]


def rebuild_engine_inputs(db, cf_store, settlements):
    """Rebuild ``mcx_trades`` (each day's Buy / Sell per contract, in price units), ``mcx_market_prices``
    (the day's ClosRate, source BROKER_CLOSE) and the broker-close settlement prices from the daily
    MCX net positions after the C/F date. Returns {day: [notes]} (kept for the API; always empty)."""
    cf_date = cf_store.cutoffs().get(EXCHANGE)
    if not cf_date:
        _swap_engine_collections(db, [], [])
        settlements.replace_broker_closes([])
        return {}
    trade_docs, price_docs, closes = [], [], {}
    net_docs = list(db["mcx_net_positions"].find({"trade_date": {"$gt": cf_date}}).sort("trade_date", ASCENDING))
    cf_docs = list(cf_store.collection.find())
    ru_docs = list(db[RU_COLLECTION].find({"date": {"$gt": cf_date}}).sort("date", ASCENDING))
    devolve_docs = list(db[DEVOLVE_COLLECTION].find({"date": {"$gt": cf_date}}))
    # Bhavcopy closes only of the contract series the account has (traded, carried, in the R&U or devolved
    # into): the engine prices nothing else, and the whole bhavcopy history is ~50x more rows.
    held = {(d["symbol"], d["expiry"], normalize_strike(d.get("strike")), d.get("option_type"))
            for docs in (net_docs, cf_docs, ru_docs, devolve_docs) for d in docs if d.get("symbol")}
    # Closing price priority (user, 2026-12-10): the broker's close first (the day's net position
    # ClosRate, then the R&U Close Rate), the MCX bhavcopy Close only for contracts the broker did not
    # price that day. On expiry day the broker's ClosRate is its settlement price (it differs from the
    # bhavcopy Close, e.g. CRUDEOIL 19NOV: 7767 vs 7869), so it also settles the expiring contract.
    bhav, have = {}, set()
    for doc in db[BHAV_CLOSE_COLLECTION].find({"symbol": {"$in": sorted({key[0] for key in held})},
                                               "date": {"$gt": cf_date}}, {"_id": 0, "imported_at": 0, "exchange": 0}):
        if (doc["symbol"], doc["expiry"], normalize_strike(doc["strike"]), doc["option_type"]) not in held:
            continue
        bhav[(doc["date"], doc["symbol"], doc["expiry"], normalize_strike(doc["strike"]), doc["option_type"])] = doc
    for doc in net_docs:
        lot = _lot_number(doc.get("lot_size") or LOT_SIZES.get(doc["underlying"]) or 1)
        identity = {f: doc.get(f) for f in IDENTITY}
        day = doc["trade_date"]
        if doc.get("buy_qty") or doc.get("sell_qty"):
            trade_docs.append({**identity, "exchange": EXCHANGE, "trade_date": day, "multiplier": lot,
                               "buy_qty": _units(doc.get("buy_qty") or 0, lot), "buy_value": doc.get("buy_value") or 0,
                               "sell_qty": _units(doc.get("sell_qty") or 0, lot), "sell_value": doc.get("sell_value") or 0,
                               "report_buy_qty": doc.get("buy_qty"), "report_sell_qty": doc.get("sell_qty")})
        if (doc.get("close_rate") or 0) > 0:
            key = (doc["symbol"], doc["expiry"], normalize_strike(doc["strike"]), doc["option_type"])
            have.add((day, *key))
            price_docs.append({**identity, "exchange": EXCHANGE, "date": day, "ltp": float(doc["close_rate"]),
                               "source": "BROKER_CLOSE", "source_file": doc.get("source_file")})
            if day <= _expiry_iso(doc["expiry"]):
                closes[key] = (identity, day, float(doc["close_rate"]), doc.get("source_file"))
    # Without an MCX bhavcopy a contract settles at the broker's last ClosRate up to its expiry day
    # (the expiry day's own close when it traded that day), once a report on or after expiry is loaded.
    for doc in cf_docs:
        key = (doc["symbol"], doc["expiry"], normalize_strike(doc["strike"]), doc["option_type"])
        closes.setdefault(key, ({f: doc.get(f) for f in IDENTITY}, doc["as_of"], float(doc["price"]),
                                doc.get("source_file")))
    # The day's MCX R&U report gives the Close Rate of every open contract, also those not traded that
    # day (absent from the day's net position); the net position's own ClosRate wins where both exist.
    for doc in ru_docs:
        day = doc["date"]
        key = (doc["symbol"], doc["expiry"], normalize_strike(doc["strike"]), doc["option_type"])
        if (day, *key) in have:
            continue
        have.add((day, *key))
        identity = {f: doc.get(f) for f in IDENTITY}
        price_docs.append({**identity, "exchange": EXCHANGE, "date": day, "ltp": doc["close_rate"],
                           "source": "BROKER_CLOSE", "source_file": doc.get("source_file")})
        if day <= _expiry_iso(doc["expiry"]) and (key not in closes or closes[key][1] < day):
            closes[key] = (identity, day, doc["close_rate"], doc.get("source_file"))
    # The bhavcopy Close only for contracts without a broker close that day (not traded, no R&U).
    for (day, *key), doc in sorted(bhav.items()):
        if (day, *key) in have:
            continue
        identity = {f: doc.get(f) for f in IDENTITY}
        price_docs.append({**identity, "exchange": EXCHANGE, "date": day, "ltp": float(doc["close"]),
                           "source": "BHAVCOPY", "source_file": doc.get("source_file")})
        key = tuple(key)
        if day <= _expiry_iso(doc["expiry"]) and (key not in closes or closes[key][1] < day):
            closes[key] = (identity, day, float(doc["close"]), doc.get("source_file"))
    # Settlement: the last close up to the expiry day (broker first on the same day), once a report on
    # or after expiry is loaded. It wins over the bhavcopy's own settlement rows (settlement_prices).
    last_day = net_docs[-1]["trade_date"] if net_docs else cf_date
    settle_docs = []
    for key, (identity, day, price, source_file) in closes.items():
        expiry = _expiry_iso(key[1])
        if expiry <= last_day and expiry > cf_date:
            settle_docs.append({"_id": "|".join(["BROKER_CLOSE", *key]), **identity, "exchange": EXCHANGE,
                                "date": expiry, "price": price, "price_date": day, "source": "BROKER_CLOSE",
                                "source_file": source_file})
    # Devolved ITM options: a futures buy / sell on the option expiry day at that day's futures close.
    day_close = {(d["date"], d["symbol"], d["expiry"]): d["ltp"] for d in price_docs
                 if d.get("instrument_name", "").startswith("FUT")}
    devolve_prices = []
    for doc in devolve_docs:
        price = day_close.get((doc["date"], doc["symbol"], doc["expiry"]))
        if price is None:
            continue  # no futures close that day yet: applied once the day's net position / bhavcopy is in
        lot = _lot_number(LOT_SIZES.get(doc["underlying"]) or 1)
        buy, sell = _units(doc["buy_lots"], lot), _units(doc["sell_lots"], lot)
        if doc.get("price") != price:
            devolve_prices.append(UpdateOne({"_id": doc["_id"]}, {"$set": {"price": price}}))
        trade_docs.append({**{f: doc.get(f) for f in IDENTITY}, "exchange": EXCHANGE, "trade_date": doc["date"],
                           "multiplier": lot, "buy_qty": buy, "buy_value": buy * price, "sell_qty": sell,
                           "sell_value": sell * price, "report_buy_qty": doc["buy_lots"],
                           "report_sell_qty": doc["sell_lots"], "devolved": True,
                           "event_kind": doc.get("kind", "DEVOLVE")})
    if devolve_prices:
        db[DEVOLVE_COLLECTION].bulk_write(devolve_prices, ordered=False)
    _swap_engine_collections(db, trade_docs, price_docs)
    settlements.replace_broker_closes(settle_docs)
    return {}


MCX_ENGINE_INDEXES = ("mcx_trades", "mcx_market_prices")


def ensure_engine_indexes(collection, name):
    """Indexes of the engine's MCX inputs: the day's trades, and prices by contract series up to a date."""
    if name == "mcx_trades":
        collection.create_index([("trade_date", ASCENDING)], name="ix_mcx_trade_date")
    else:
        collection.create_index([("symbol", ASCENDING), ("strike", ASCENDING), ("date", ASCENDING)],
                                name="ix_mcx_price_symbol_strike_date")


def _swap_engine_collections(db, trade_docs, price_docs):
    """Replace ``mcx_trades`` and ``mcx_market_prices`` with the rebuilt rows: written to a side collection
    and renamed over the old one, so a reader never sees an empty or half-written collection and a failure
    while building leaves the previous data in place."""
    for name, docs in (("mcx_trades", trade_docs), ("mcx_market_prices", price_docs)):
        side = db[f"{name}_rebuild"]
        side.drop()
        ensure_engine_indexes(side, name)
        if docs:
            side.insert_many(docs)
        side.rename(name, dropTarget=True)


def _lot_number(lot):
    """A lot size as MongoDB can store it (a fractional lot size is a Decimal in the contract master)."""
    return float(lot) if isinstance(lot, Decimal) else lot


class McxEngineCarryForward:
    """The MCX C/F as the engine sees it: quantities in price units (qty x multiplier)."""

    def __init__(self, store):
        self.store = store
        self.collection = store.collection

    def cutoffs(self):
        return self.store.cutoffs()

    def status(self):
        return self.store.status()

    def positions(self, exchange, query=None):
        docs = []
        for doc in self.store.positions(exchange, query):
            doc = dict(doc)
            doc["report_qty"] = doc["qty"]
            doc["qty"] = _units(doc["qty"], doc.get("multiplier"))
            docs.append(doc)
        return docs


class McxBackoffice(Backoffice):
    """The NSE / BSE Backoffice engine, unchanged, reading MCX's own collections."""

    def __init__(self, db, cf_store, settlements, cf_costs=None):  # noqa: super().__init__ would bind NSE / BSE
        self.db = db
        self.market_prices = db["mcx_market_prices"]
        self.carry_forward = McxEngineCarryForward(cf_store)
        self.closing_rates = None
        self.net = db["mcx_trades"]
        self.opening_pnl = cf_costs or McxCfCostStore(db, cf_store)
        self.bhavcopy = settlements

    @staticmethod
    def _exchanges(filters):
        return [EXCHANGE]

    def filter_options(self, exchange=None):
        cf = self.carry_forward.collection
        symbols = set(self.net.distinct("symbol")) | set(cf.distinct("symbol"))
        instruments = set(self.net.distinct("instrument_name")) | set(cf.distinct("instrument_name"))
        days = sorted(self.net.distinct("trade_date"))
        return {"symbols": sorted(s for s in symbols if s), "instruments": sorted(i for i in instruments if i),
                "first_date": days[0] if days else None, "last_date": days[-1] if days else None,
                "carry_forward": self.carry_forward.status()}

    # ------------------------------------------------------------------ charges
    def _charge_store(self):
        return McxChargeStore(self.db)

    def _charge_values(self, filters, ledger=None):  # MCX expiry: devolvements and close-outs below
        """{(date, kind): [buy value, sell value]} of the period's MCX turnover.

        As the broker charges expiry (checked against the broker's November 2026 charges): the
        exchange's close-out of expiring options (``mcx_expiry_closeouts``, known once the day's
        trades are loaded) is not turnover; the ITM options devolved into futures pay, as exercised
        options (EXERCISE), CTT on the intrinsic value of the long positions (the close-out sell value)
        and the SEBI fee on strike x qty of long and short positions; the futures they devolve into
        (DEVOLVED) pay CTT on the sell side at the day's futures close; a delivery allocation (DELIVERY)
        pays the exchange charges and the SEBI fee only; expiry settlements pay none (GST as usual)."""
        cutoffs = self.carry_forward.cutoffs()
        query = self._day_match(filters, EXCHANGE, cutoffs)
        values = {}
        self._exercise_values(filters, cutoffs, query, values)
        group_id = {"date": "$trade_date", "fut": {"$eq": [{"$substrCP": ["$instrument_name", 0, 3]}, "FUT"]},
                    "devolved": {"$eq": ["$devolved", True]}, "event": "$event_kind"}
        sums = {"buy_value": {"$sum": "$buy_value"}, "sell_value": {"$sum": "$sell_value"}}
        for sign, collection in ((1, self.net), (-1, self.db[CLOSEOUT_COLLECTION])):
            for doc in collection.aggregate([{"$match": query}, {"$group": {"_id": group_id, **sums}}]):
                ident = doc["_id"]
                kind = ("DELIVERY" if ident.get("event") == "DELIVERY" else "DEVOLVED" if ident["devolved"]
                        else "FUT" if ident["fut"] else "OPT")
                pair = values.setdefault((ident["date"], kind), [0.0, 0.0])
                pair[0] += sign * (doc["buy_value"] or 0)
                pair[1] += sign * (doc["sell_value"] or 0)
        return values

    def _exercise_values(self, filters, cutoffs, query, values):
        """Add {(date, "EXERCISE"): [long intrinsic value, strike value]} of the options devolved in the period."""
        for doc in self.db[CLOSEOUT_COLLECTION].aggregate([
                {"$match": query}, {"$group": {"_id": "$trade_date", "sell_value": {"$sum": "$sell_value"}}}]):
            values.setdefault((doc["_id"], "EXERCISE"), [0.0, 0.0])[0] += doc["sell_value"] or 0
        cutoff = cutoffs.get(EXCHANGE)
        for doc in self.db[DEVOLVE_COLLECTION].find({**filters.contract_query(), "kind": {"$ne": "DELIVERY"}}):
            day = doc["date"]
            if not filters.in_range(day) or (cutoff and day <= cutoff) or doc.get("price") is None:
                continue  # no price yet: not booked (rebuild_engine_inputs)
            lot = float(LOT_SIZES.get(doc["underlying"]) or 1)
            if doc.get("detail"):
                strike_value = sum(abs(d["option_lots"]) * lot * float(d["strike"]) for d in doc["detail"])
            else:  # a hand entry without the options: the futures value is the closest known
                strike_value = (doc["buy_lots"] + doc["sell_lots"]) * lot * doc["price"]
            values.setdefault((day, "EXERCISE"), [0.0, 0.0])[1] += strike_value


# --------------------------------------------------------------------------- charges
CHARGE_RATES_COLLECTION = "mcx_charge_rates"
# Rupees per crore of turnover (options: premium turnover), GST as a percentage.
DEFAULT_CHARGE_RATES = {
    "ctt_fut_sell": 1000.0, "ctt_opt_sell": 5000.0,      # Commodity Transaction Tax, sell side
    "stamp_fut_buy": 200.0, "stamp_opt_buy": 300.0,      # stamp duty, buy side
    "toc_fut": 210.0, "toc_opt": 4180.0,                 # exchange transaction charges, both sides
    "sebi_fut": 10.0, "sebi_opt": 10.0,                  # SEBI turnover fee, both sides
    "ctt_exercise": 10.0,                                # CTT on the intrinsic value of long ITM options at expiry
    "gst_pct": 18.0,                                    # GST on transaction charges + SEBI fee
}


class McxChargeStore(ChargeRateStore):
    """The MCX charge rates (one document); unset rates fall back to ``DEFAULT_CHARGE_RATES``."""

    def __init__(self, db):
        super().__init__(db, CHARGE_RATES_COLLECTION, DEFAULT_CHARGE_RATES)
