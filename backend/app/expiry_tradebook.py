"""Load MCX trade-wise files (e.g. Trade_MCX_CO_0_TM_55930_20261127_F_0000.csv) into ``expiry_tradebook``.

One document per exchange trade. A file holds one trade date; loading it again replaces that
date. The files have no header; the column positions are those of the exchange's trade file.
After loading, the day's net position minus these trades gives the exchange's expiry close-outs:
ITM options devolve into futures (``mcx_devolvements``, replacing hand entries of that day) and
the close-outs are kept in ``mcx_expiry_closeouts`` so they carry no charges.

    python -m app.expiry_tradebook ../Trade_MCX_CO_0_TM_55930_20261117_F_0000.csv [...]
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

from pymongo import ASCENDING

COLLECTION = "expiry_tradebook"
BATCH = 20_000

# column -> (field, type)
COLUMNS = {
    0: ("trade_date", str), 1: ("business_date", str), 2: ("segment", str), 3: ("clearing", str),
    4: ("exchange", str), 5: ("member", str), 6: ("clearing_member", str), 7: ("instrument_type", str),
    8: ("token", str), 10: ("symbol", str), 12: ("expiry", str), 13: ("actual_expiry", str),
    14: ("strike", float), 15: ("option_type", str), 16: ("description", str), 17: ("client_type", str),
    18: ("client", str), 24: ("side", str), 25: ("lots", int), 26: ("board_lot", int), 27: ("price", float),
    28: ("trade_id", str), 29: ("order_type", str), 30: ("trade_time", str), 31: ("modified_time", str),
    32: ("order_id", str), 33: ("order_time", str), 34: ("ctcl_id", str), 35: ("branch", str), 41: ("remarks", str),
}


class TradebookError(ValueError):
    pass


def _value(kind, text):
    text = text.strip()
    if kind is str:
        return text or None
    return kind(float(text)) if text else None


def parse_rows(path):
    """Yield one document per trade line of the file (blank lines skipped)."""
    name = Path(path).name
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for line, row in enumerate(csv.reader(handle), start=1):
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) < 42:
                raise TradebookError(f"{name} line {line}: {len(row)} columns, expected 46")
            doc = {field: _value(kind, row[index]) for index, (field, kind) in COLUMNS.items()}
            if doc["instrument_type"] not in ("FUO", "COF") or doc["side"] not in ("B", "S"):
                raise TradebookError(f"{name} line {line}: not an MCX trade row")
            if doc["lots"] is None or doc["price"] is None:
                raise TradebookError(f"{name} line {line}: lots or price is blank")
            doc["value"] = doc["lots"] * doc["price"]  # per unit of quotation; x lot size for rupees
            doc["source_file"] = name
            doc["source_line"] = line
            yield doc


def load_file(db, path):
    """Replace the file's trade date in ``expiry_tradebook``; returns a summary."""
    collection = db[COLLECTION]
    collection.create_index([("trade_date", ASCENDING), ("symbol", ASCENDING), ("expiry", ASCENDING),
                             ("strike", ASCENDING), ("option_type", ASCENDING)])
    now = datetime.now(timezone.utc)
    day, batch, count, seen = None, [], 0, set()
    stats = {"FUO": 0, "COF": 0}

    def flush():
        if batch:
            collection.insert_many(batch, ordered=False)
            batch.clear()

    for doc in parse_rows(path):  # first pass: the whole file is valid and of one day, before anything is deleted
        if day is None:
            day = doc["trade_date"]
        elif doc["trade_date"] != day:
            raise TradebookError(f"{Path(path).name}: more than one trade date ({day}, {doc['trade_date']})")
    if day is None:
        raise TradebookError(f"{Path(path).name}: no trades")
    collection.delete_many({"trade_date": day})
    for doc in parse_rows(path):
        key = f"{day}|{doc['trade_id']}|{doc['side']}"
        if key in seen:  # the same trade id twice: keep both, tell them apart by line
            key = f"{key}|{doc['source_line']}"
        seen.add(key)
        doc["_id"] = key
        doc["imported_at"] = now
        batch.append(doc)
        count += 1
        stats[doc["instrument_type"]] += 1
        if len(batch) >= BATCH:
            flush()
    flush()
    if day is None:
        raise TradebookError(f"{Path(path).name}: no trades")
    return {"file": Path(path).name, "trade_date": day, "trades": count,
            "options": stats["FUO"], "futures": stats["COF"]}


def apply_day(store, day):
    """Use a loaded day: ITM options devolved into futures and the exchange's option close-outs (no charges)."""
    store.rebuild_mcx()  # the day's futures close must be in the engine prices first
    result = store.mcx_devolve.import_tradebook(day, store.mcx_futures_close)
    store.rebuild_mcx()
    return result


def main(paths):
    from .database import MongoStore
    store = MongoStore()
    try:
        for path in paths:
            loaded = load_file(store.db, path)
            print(loaded, flush=True)
            applied = apply_day(store, loaded["trade_date"])
            for d in applied["devolved"]:
                print(f"   devolved {d['contract']}: bought {d['buy_lots']} sold {d['sell_lots']} lots", flush=True)
            print(f"   {applied['closeouts']} option close-outs (value {applied['closeout_value']:,.2f}) excluded from charges",
                  flush=True)
    finally:
        store.close()


if __name__ == "__main__":
    main(sys.argv[1:])
