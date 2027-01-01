"""Daily comparison of the two brokers (Motilal and HKKR): the same trading date and exchange, read from
each broker's own database. Nothing is written; each broker's data and P&L stay as they are."""

from .backoffice import ReportFilters, normalize_strike
from .brokers import BROKERS, broker_list

EXCHANGES = ("NSE", "BSE", "MCX")
# Net position columns compared contract by contract (qty in units for NSE / BSE, lots for MCX).
POSITION_FIELDS = ("buy_qty", "sell_qty", "net_qty", "buy_value", "sell_value", "net_value", "close_rate", "mtm")
# MTM is each broker's own report column and the brokers calculate it differently (e.g. HKKR marks expiring
# options to the index close), so it is shown but does not decide Match / Different.
STATUS_FIELDS = tuple(f for f in POSITION_FIELDS if f != "mtm")
TOTAL_FIELDS = ("buy_qty", "sell_qty", "net_qty", "buy_value", "sell_value", "net_value", "mtm")
# The day's Backoffice P&L figures compared.
PNL_FIELDS = ("buy_value", "sell_value", "realized_pnl", "unrealized_pnl", "mtm_pnl", "charges", "net_mtm",
              "open_positions")
TOLERANCE = 0.005  # below half a paisa is equal
STATUS_ORDER = {"DIFFERENT": 0, **{f"ONLY_{b}": i + 1 for i, b in enumerate(BROKERS)}, "MATCH": 9}


def _collection(exchange):
    return "mcx_net_positions" if exchange == "MCX" else "net_positions"


def _query(exchange, day):
    return {"trade_date": day} if exchange == "MCX" else {"trade_date": day, "exchange": exchange}


def _num(value):
    return float(value or 0)


def _round(value):
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def compare_days(stores):
    """[{date, exchange, brokers: [...]}], newest first: the days with a net position at either broker."""
    found = {}
    for broker, store in stores.items():
        for coll in ("net_positions", "mcx_net_positions"):
            for r in store.db[coll].aggregate([{"$group": {"_id": {"d": "$trade_date", "e": "$exchange"}}}]):
                found.setdefault((r["_id"]["d"], r["_id"]["e"]), set()).add(broker)
    order = list(BROKERS)
    return [{"date": d, "exchange": e, "brokers": sorted(b, key=order.index)}
            for (d, e), b in sorted(found.items(), key=lambda item: (item[0][0], item[0][1]), reverse=True)]


def compare_net_positions(stores, exchange, day):
    """The day's net position rows of both brokers matched by contract, with what differs."""
    by_key = {}
    for broker, store in stores.items():
        for d in store.db[_collection(exchange)].find(_query(exchange, day)):
            key = (d.get("exchange"), d["symbol"], d["expiry"], normalize_strike(d.get("strike")), d.get("option_type"))
            row = by_key.setdefault(key, {
                "exchange": d.get("exchange"), "symbol": d["symbol"], "expiry": d["expiry"],
                "expiry_date": d.get("expiry_date"), "strike": d.get("strike"), "option_type": d.get("option_type"),
                "underlying": d.get("underlying"), "instrument_name": d.get("instrument_name"), "values": {}})
            row["values"][broker] = {f: d.get(f) for f in POSITION_FIELDS}
    rows = []
    counts = {"MATCH": 0, "DIFFERENT": 0, **{f"ONLY_{b}": 0 for b in BROKERS}}
    first, second = list(BROKERS)
    for row in by_key.values():
        values = row["values"]
        if first in values and second in values:
            diffs = {f: _round(_num(values[second][f]) - _num(values[first][f])) for f in STATUS_FIELDS
                     if abs(_num(values[second][f]) - _num(values[first][f])) > TOLERANCE}
            row["status"] = "DIFFERENT" if diffs else "MATCH"
            row["differences"] = diffs  # second broker minus first
        else:
            row["status"] = f"ONLY_{next(iter(values))}"
            row["differences"] = {}
        counts[row["status"]] += 1
        rows.append(row)
    rows.sort(key=lambda r: (STATUS_ORDER.get(r["status"], 5), r.get("underlying") or "", r.get("expiry_date") or "",
                             r.get("option_type") or "", _num(r.get("strike"))))
    totals = {}
    for broker in BROKERS:
        sums = {f: 0.0 for f in TOTAL_FIELDS}
        contracts = 0
        for row in rows:
            if broker in row["values"]:
                contracts += 1
                for f in TOTAL_FIELDS:
                    sums[f] += _num(row["values"][broker][f])
        totals[broker] = {"contracts": contracts, **{f: _round(v) for f, v in sums.items()}}
    return {"date": day, "exchange": exchange, "brokers": broker_list(), "counts": counts, "totals": totals,
            "rows": rows}


def compare_mismatches(stores, exchange):
    """{date: [what differs]} for the days both brokers have a net position on this exchange: the contract rows
    (Different / only one broker) and the Day P&L figures. A day missing from the result matches on every value."""
    days = [d["date"] for d in compare_days(stores) if d["exchange"] == exchange and len(d["brokers"]) == len(BROKERS)]
    if not days:
        return {}
    pnl = {}
    for broker, store in stores.items():
        try:
            backoffice = store.mcx_backoffice if exchange == "MCX" else store.backoffice
            rows = backoffice.daily(ReportFilters(exchange=exchange, date_from=min(days), date_to=max(days)),
                                    limit=100000)["rows"]
            pnl[broker] = {r["date"]: r for r in rows}
        except ValueError:  # e.g. no C/F for this broker: its P&L can't match (a database error is not a mismatch)
            pnl[broker] = None
    out = {}
    first, second = list(BROKERS)
    for day in days:
        reasons = []
        counts = compare_net_positions(stores, exchange, day)["counts"]
        if any(n for status, n in counts.items() if status != "MATCH"):
            reasons.append("net position")
        a = (pnl[first] or {}).get(day)
        b = (pnl[second] or {}).get(day)
        if pnl[first] is None or pnl[second] is None or (a is None) != (b is None) or (
                a and any(abs(_num(b.get(f)) - _num(a.get(f))) > TOLERANCE for f in PNL_FIELDS)):
            reasons.append("P&L")
        if reasons:
            out[day] = reasons
    return out


def compare_pnl(stores, exchange, day):
    """The day's Backoffice P&L (same engine and figures as the Backoffice page) of each broker."""
    filters = ReportFilters(exchange=exchange, date_from=day, date_to=day)
    out = {}
    for broker, store in stores.items():
        try:
            backoffice = store.mcx_backoffice if exchange == "MCX" else store.backoffice
            rows = backoffice.daily(filters, limit=1)["rows"]
            out[broker] = {"row": {f: rows[0].get(f) for f in PNL_FIELDS} if rows else None, "error": None}
        except Exception as exc:  # e.g. no C/F imported for this broker yet
            out[broker] = {"row": None, "error": str(exc)}
    return {"date": day, "exchange": exchange, "brokers": broker_list(), "fields": list(PNL_FIELDS), "values": out}
