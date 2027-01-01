"""HKKR's C/F cost, taken from Motilal (the same account).

HKKR's C/F statement carries each open position at the previous day's close: it does not show the price the
position was opened at. Motilal's records do (its own C/F cost and every trade since, first in first out), and
the user confirmed Motilal's P&L is exact. So the cost of HKKR's MCX C/F is Motilal's open FIFO lots at the
close of the HKKR C/F date, contract by contract. Stored only in HKKR's ``mcx_cf_costs``; nothing in Motilal
is changed. With it HKKR's Realised and Unrealised split as Motilal's; the day P&L is the same either way.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .backoffice import ReportFilters
from .mcx import EXCHANGE, McxError, _units

QTY_TOLERANCE = 1e-6


def copy_mcx_cf_cost(reference, target):
    """Copy ``reference`` (Motilal MongoStore)'s open MCX lots at ``target`` (HKKR MongoStore)'s C/F date into
    ``target``'s C/F cost. Every C/F contract must be open in Motilal with the same quantity, or nothing is
    stored (the positions would not be the same account's)."""
    cf_date = target.mcx.cutoffs().get(EXCHANGE)
    if not cf_date:
        raise McxError("import the HKKR MCX C/F first.")
    ref_cf = reference.mcx.cutoffs().get(EXCHANGE)
    if not ref_cf or ref_cf > cf_date:
        raise McxError(f"Motilal's MCX data starts after the HKKR C/F date {cf_date}; its cost is not known there.")
    reference.contracts.load()
    ledger = reference.mcx_backoffice._ledger(ReportFilters(exchange=EXCHANGE), upto=cf_date)
    open_lots = {}
    for entry in ledger.values():
        qty, _, day = reference.mcx_backoffice._closing(entry, cf_date)
        if qty:
            meta = entry["meta"]
            _id = "|".join([EXCHANGE, meta["symbol"], meta["expiry"], str(meta["strike"]), meta["option_type"]])
            record = dict(entry["days"])[day]
            open_lots[_id] = [list(lot) for lot in record["closing_lots"]]

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    docs, problems = [], []
    for position in target.mcx.collection.find():
        lots = open_lots.pop(position["_id"], None)
        units = _units(position["qty"], position.get("multiplier"))
        if lots is None:
            problems.append(f"{position['_id']}: open in HKKR ({position['qty']} lots), not in Motilal")
            continue
        if abs(sum(q for q, _ in lots) - units) > QTY_TOLERANCE:
            problems.append(f"{position['_id']}: HKKR {units} units, Motilal {sum(q for q, _ in lots)}")
            continue
        docs.append({"_id": position["_id"], "as_of": cf_date, "qty": position["qty"],
                     "multiplier": position.get("multiplier"), "cost": sum(abs(q) * p for q, p in lots),
                     "lots": lots, "close_rate": position.get("price"),
                     "source_file": f"Motilal open lots at the {cf_date} close", "imported_at": now})
    problems += [f"{_id}: open in Motilal, not in the HKKR C/F" for _id in sorted(open_lots)]
    if problems:
        raise McxError(f"{len(problems)} C/F contract(s) differ between HKKR and Motilal, so the cost was not copied. "
                       f"First: {problems[0]}")
    target.mcx_cf_costs.collection.delete_many({})
    if docs:
        target.mcx_cf_costs.collection.insert_many(docs)
    return {"as_of": cf_date, "contracts": len(docs), "lots": sum(len(d["lots"]) for d in docs),
            "check": target.mcx_cf_costs.check()}


def copy_cf_cost(reference, target):
    """The same for NSE / BSE: ``reference`` (Motilal)'s open FIFO lots at ``target`` (HKKR)'s C/F date become the
    cost of HKKR's C/F (``opening_pnl`` cost rows + ``cf_lots``). Only the cost of the positions open on the C/F
    date is copied; every trade after it is HKKR's own net position. Every C/F contract must be open in Motilal
    with the same quantity, or nothing is stored."""
    from .opening_pnl import OpeningPnlError

    cutoffs = target.backoffice.carry_forward.cutoffs()
    if not cutoffs:
        raise OpeningPnlError("import the HKKR Carry Forward first.")
    ref_cutoffs = reference.backoffice.carry_forward.cutoffs()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows, lot_docs, problems = [], [], []
    for exchange, cf_date in sorted(cutoffs.items()):
        if not ref_cutoffs.get(exchange) or ref_cutoffs[exchange] > cf_date:
            raise OpeningPnlError(f"Motilal's {exchange} data starts after the HKKR C/F date {cf_date}; its cost is "
                                  "not known there.")
        ledger = reference.backoffice._ledger(ReportFilters(exchange=exchange), upto=cf_date)
        open_lots = {}
        for entry in ledger.values():
            qty, _, day = reference.backoffice._closing(entry, cf_date)
            if qty:
                meta = entry["meta"]
                _id = "|".join([exchange, meta["symbol"], meta["expiry"], str(meta["strike"]), meta["option_type"]])
                open_lots[_id] = [list(lot) for lot in dict(entry["days"])[day]["closing_lots"]]
        for position in target.backoffice.carry_forward.collection.find({"exchange": exchange}):
            _id = position["_id"]
            lots = open_lots.pop(_id, None)
            if lots is None:
                problems.append(f"{_id}: open in HKKR ({position['qty']}), not in Motilal")
                continue
            if abs(sum(q for q, _ in lots) - position["qty"]) > QTY_TOLERANCE or len({q > 0 for q, _ in lots}) != 1:
                problems.append(f"{_id}: HKKR {position['qty']}, Motilal {sum(q for q, _ in lots)}")
                continue
            cost = sum(abs(q) * p for q, p in lots)
            rows.append({"_id": _id, "exchange": exchange, "symbol": position["symbol"],
                         "instrument_name": position.get("instrument_name"), "as_of": cf_date,
                         "unrealised_qty": position["qty"], "cost_value": cost,
                         "cost_price": cost / abs(position["qty"]), "close_rate": position.get("price"),
                         "source_file": f"Motilal open lots at the {cf_date} close", "imported_at": now})
            lot_docs.append({"_id": f"{_id}@{cf_date}", "as_of": cf_date, "lots": lots,
                             "source": f"Motilal open lots at the {cf_date} close"})
        problems += [f"{_id}: open in Motilal, not in the HKKR C/F" for _id in sorted(open_lots)]
    if problems:
        raise OpeningPnlError(f"{len(problems)} C/F contract(s) differ between HKKR and Motilal, so the cost was not "
                              f"copied. First: {problems[0]}")
    store = target.backoffice.opening_pnl
    store.rows.delete_many({})
    store.cf_lots.delete_many({})
    if rows:
        store.rows.insert_many(rows)
        store.cf_lots.insert_many(lot_docs)
    return {"as_of": cutoffs, "contracts": len(rows), "lots": sum(len(d["lots"]) for d in lot_docs)}
