"""MCX contract master: the lot size of every MCX commodity.

The daily MCX net position gives quantities in lots; the engine needs them in price units (lots x lot
size). ``LOT_SIZES`` is the live table the parsers and the engine read. It is filled from three
sources, in this order of trust:

1. ``SEED_LOT_SIZES`` below: MCX contract specifications, each checked against the broker's files
   (MTM = Net Value + Net Qty x ClosRate x lot) or MCX bhavcopies (turnover / (lots x price)).
2. The ``mcx_lot_sizes`` collection (in the shared Motilal database, since a lot size is a fact of
   the exchange, not of the broker): lot sizes entered by hand (source MANUAL) or learned from an
   uploaded file (NET_POSITION, BHAVCOPY). A stored lot size overrides the seed.
3. Learning while a file is imported. A commodity missing from the table is not an error:
   - a row with an open Net Qty proves its lot size: (MTM - Net Value) / (Net Qty x ClosRate),
     the same value on every such row of that commodity;
   - an MCX bhavcopy gives value / (lots x high) <= lot <= value / (lots x low) for every traded
     futures contract; the lot size is learned when exactly one whole number fits all of them.
   A learned lot size is stored, so the next file of that commodity is checked against it.

A new commodity therefore needs no code change. Only a commodity seen solely in squared-off rows of
a net position (no open quantity, nothing to learn from) is imported without a lot size; its P&L does
not depend on it (sell value - buy value), and its rows take the lot size once it is known.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from decimal import Decimal

LOT_COLLECTION = "mcx_lot_sizes"

# Lot size = the quantity of one lot in the unit the price is quoted in (GOLD: 1 kg quoted per 10 g = 100).
SEED_LOT_SIZES = {
    # Bullion
    "GOLD": 100, "GOLDM": 10, "GOLDGUINEA": 1, "GOLDPETAL": 1, "GOLDTEN": 1,
    "SILVER": 30, "SILVERM": 5, "SILVERMIC": 1, "SILVER100": 10,
    # Base metals (price per kg)
    "ALUMINIUM": 5000, "ALUMINI": 1000, "COPPER": 2500, "LEAD": 5000, "LEADMINI": 1000,
    "ZINC": 5000, "ZINCMINI": 1000, "NICKEL": 250,
    # Energy
    "CRUDEOIL": 100, "CRUDEOILM": 10, "NATURALGAS": 1250, "NATGASMINI": 250,
    "ELECDMBL": 50,  # electricity monthly futures: 50 MWh, price per MWh (broker MTM, 21-12-2026)
    # Agri
    "MENTHAOIL": 360, "CARDAMOM": 100,
}
SOURCES = ("SEED", "MANUAL", "NET_POSITION", "BHAVCOPY")

LOT_SIZES: dict[str, Decimal | int] = dict(SEED_LOT_SIZES)


def _clean(value):
    """A lot size as an int when whole, else a Decimal (e.g. 0.5)."""
    value = Decimal(str(value))
    if value <= 0:
        raise ValueError("a lot size must be positive")
    return int(value) if value == value.to_integral_value() else value.normalize()


def lot_from_rows(samples, tolerance=Decimal("0.05")):
    """The lot size proved by a commodity's open rows: ``samples`` = [(net_qty, close, mtm - net_value)].

    Each open row gives (mtm - net_value) / (net_qty x close). The lot size is the whole number (or, below
    1, the 4-decimal value) nearest to them that reproduces every row's MTM within the report's rounding.
    None when no row proves it (no open quantity)."""
    usable = [(Decimal(q), Decimal(c), Decimal(d)) for q, c, d in samples if q and c and c > 0]
    ratios = sorted(d / (q * c) for q, c, d in usable)
    ratios = [r for r in ratios if r > 0]
    if not ratios:
        return None
    middle = ratios[len(ratios) // 2]
    lot = Decimal(round(middle)) if middle >= 1 else middle.quantize(Decimal("0.0001"))
    if lot <= 0:
        return None
    for q, c, d in usable:
        if abs(q * c * lot - d) > max(tolerance, abs(q) * lot * Decimal("0.005")):
            return None
    return _clean(lot)


def lot_from_bhavcopy(bounds):
    """The one whole lot size inside every [low, high] bound of a commodity (see the module doc), else None."""
    low = max(b[0] for b in bounds)
    high = min(b[1] for b in bounds)
    first, last = math.ceil(low - 1e-6), math.floor(high + 1e-6)
    return first if first == last and first >= 1 else None


class McxContractMaster:
    """The ``mcx_lot_sizes`` collection and the live ``LOT_SIZES`` table built from it."""

    def __init__(self, db):
        self.collection = db[LOT_COLLECTION]

    def load(self):
        """Rebuild ``LOT_SIZES`` (in place, so every module sees it): the seed, then the stored lot sizes."""
        table = dict(SEED_LOT_SIZES)
        for doc in self.collection.find({}, {"lot_size": 1}):
            table[doc["_id"]] = _clean(doc["lot_size"])
        # Never empty in between: another request's thread may be reading the table right now.
        LOT_SIZES.update(table)
        for stale in [key for key in LOT_SIZES if key not in table]:
            LOT_SIZES.pop(stale, None)
        return LOT_SIZES

    def learn(self, found, source, source_file=None):
        """Store lot sizes learned from a file ({underlying: lot}); only commodities not yet in the table.
        Returns the ones stored."""
        self.load()
        stored = {}
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for underlying, lot in sorted(found.items()):
            if underlying in LOT_SIZES or lot is None:
                continue
            lot = _clean(lot)
            self.collection.replace_one({"_id": underlying}, {
                "_id": underlying, "lot_size": float(lot), "source": source, "source_file": source_file,
                "updated_at": now}, upsert=True)
            LOT_SIZES[underlying] = lot
            stored[underlying] = lot
        return stored

    def set(self, underlying, lot_size, note=None):
        """Set (or, with lot_size 0, remove) a hand-entered lot size; it overrides the seed."""
        underlying = str(underlying or "").strip().upper()
        if not underlying.isalnum():
            raise ValueError("give the MCX commodity symbol, e.g. NGLITE.")
        if not lot_size:
            self.collection.delete_one({"_id": underlying})
            self.load()
            return {"underlying": underlying, "deleted": True, "lot_size": LOT_SIZES.get(underlying)}
        lot = _clean(lot_size)
        self.collection.replace_one({"_id": underlying}, {
            "_id": underlying, "lot_size": float(lot), "source": "MANUAL", "source_file": note,
            "updated_at": datetime.now(timezone.utc).replace(tzinfo=None)}, upsert=True)
        self.load()
        return {"underlying": underlying, "lot_size": lot}

    def rows(self):
        stored = {d["_id"]: d for d in self.collection.find()}
        self.load()
        out = []
        for underlying, lot in sorted(LOT_SIZES.items()):
            doc = stored.get(underlying)
            out.append({"underlying": underlying, "lot_size": lot,
                        "source": doc["source"] if doc else "SEED",
                        "seed": SEED_LOT_SIZES.get(underlying),
                        "source_file": doc.get("source_file") if doc else None,
                        "updated_at": doc.get("updated_at") if doc else None})
        return out
