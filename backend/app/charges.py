"""Statutory charges on traded turnover (NSE / BSE and MCX).

Rates are rupees per crore of turnover; option turnover is the premium. The securities
transaction tax (STT on NSE / BSE, CTT on MCX) is reported in the ``ctt`` field.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .carry_forward import CarryForwardError

CRORE = 10_000_000
CHARGE_FIELDS = ("ctt", "stamp", "toc", "sebi", "gst", "charges")

NSE_BSE_CHARGE_RATES_COLLECTION = "charge_rates"
NSE_BSE_DEFAULT_CHARGE_RATES = {
    "stt_fut_sell": 5000.0, "stt_opt_sell": 15000.0,     # Securities Transaction Tax, sell side
    "stamp_fut_buy": 200.0, "stamp_opt_buy": 300.0,      # stamp duty, buy side
    "toc_fut": 183.0, "toc_opt": 3553.0,                 # NSE exchange transaction charges, both sides
    "toc_fut_bse": 183.0, "toc_opt_bse": 3250.0,         # BSE exchange transaction charges, both sides
    "sebi_fut": 10.0, "sebi_opt": 10.0,                  # SEBI turnover fee, both sides
    "stt_exercise": 15000.0,                             # STT on the intrinsic value of long ITM options at expiry
    "gst_pct": 18.0,                                     # GST on transaction charges + SEBI fee
}


class ChargeRateError(CarryForwardError):
    pass


def _tax_rate(rates, kind):
    return rates.get(f"ctt_{kind}_sell", rates.get(f"stt_{kind}_sell", 0.0))


def day_charges_for(rates, futures, buy_value, sell_value):
    """One day's charges on futures (``futures``) or options turnover."""
    kind = "fut" if futures else "opt"
    turnover = buy_value + sell_value
    ctt = sell_value * _tax_rate(rates, kind) / CRORE
    stamp = buy_value * rates[f"stamp_{kind}_buy"] / CRORE
    toc = turnover * rates[f"toc_{kind}"] / CRORE
    sebi = turnover * rates[f"sebi_{kind}"] / CRORE
    gst = (toc + sebi) * rates["gst_pct"] / 100
    return {"ctt": ctt, "stamp": stamp, "toc": toc, "sebi": sebi, "gst": gst, "charges": ctt + stamp + toc + sebi + gst}


def event_charges_for(rates, kind, buy_value, sell_value):
    """Futures booked by an MCX expiry event, as the broker charges them (checked against its November
    2026 charges): DEVOLVED (ITM options -> futures) CTT on the sell side only (their SEBI fee is on
    the options' strike x qty, an EXERCISE charge); DELIVERY (a tender-period allocation) exchange
    charges + SEBI fee. No stamp duty on either; GST on exchange charges + SEBI."""
    turnover = buy_value + sell_value
    ctt = sell_value * _tax_rate(rates, "fut") / CRORE if kind == "DEVOLVED" else 0.0
    toc = turnover * rates["toc_fut"] / CRORE if kind == "DELIVERY" else 0.0
    sebi = turnover * rates["sebi_fut"] / CRORE if kind == "DELIVERY" else 0.0
    gst = (toc + sebi) * rates["gst_pct"] / 100
    return {"ctt": ctt, "stamp": 0.0, "toc": toc, "sebi": sebi, "gst": gst, "charges": ctt + toc + sebi + gst}


def exercise_charges_for(rates, intrinsic_value, strike_value):
    """Options settled ITM at expiry (NSE / BSE) or devolved into futures (MCX), as the broker charges
    them (checked against its November 2026 charges): STT / CTT on the intrinsic value of long positions
    exercised (``intrinsic_value``) and the SEBI fee on strike x qty of every ITM position exercised or
    assigned (``strike_value``); GST on SEBI. No stamp duty or exchange charges."""
    ctt = intrinsic_value * rates.get("stt_exercise", rates.get("ctt_exercise", 0.0)) / CRORE
    sebi = strike_value * rates["sebi_opt"] / CRORE
    gst = sebi * rates["gst_pct"] / 100
    return {"ctt": ctt, "stamp": 0.0, "toc": 0.0, "sebi": sebi, "gst": gst, "charges": ctt + sebi + gst}


def _bse_rates(rates):
    """BSE turnover: the BSE exchange charges in place of NSE's."""
    return {**rates, "toc_fut": rates.get("toc_fut_bse", rates["toc_fut"]),
            "toc_opt": rates.get("toc_opt_bse", rates["toc_opt"])}


def charge_totals(rates, values, by="day"):
    """Sum charges of {(date, kind): [a, b]} per day, month (``by="month"``) or the whole period
    (``by=None``). kind: FUT / OPT [buy value, sell value] (BSE_FUT / BSE_OPT at BSE's exchange
    charges); EXERCISE [intrinsic value of long ITM, strike value of all ITM]; or an MCX expiry
    event DEVOLVED / DELIVERY [buy value, sell value]."""
    totals = {}
    for (day, kind), (buy_value, sell_value) in values.items():
        group = day if by == "day" else day[:7] if by == "month" else None
        if kind in ("DEVOLVED", "DELIVERY"):
            charges = event_charges_for(rates, kind, buy_value, sell_value)
        elif kind == "EXERCISE":
            charges = exercise_charges_for(rates, buy_value, sell_value)
        else:
            bse = kind.startswith("BSE_")
            charges = day_charges_for(_bse_rates(rates) if bse else rates, kind.endswith("FUT"),
                                      max(buy_value, 0.0), max(sell_value, 0.0))
        target = totals.setdefault(group, dict.fromkeys(CHARGE_FIELDS, 0.0))
        for name in CHARGE_FIELDS:
            target[name] += charges[name]
    return {group: {name: round(value, 2) for name, value in found.items()} for group, found in totals.items()}


def with_charges(row, charges):
    """Attach a period's charges to a report row; Net MTM = broker MTM - charges."""
    charges = charges or dict.fromkeys(CHARGE_FIELDS, 0.0)
    row["charge_detail"] = charges
    row["charges"] = charges["charges"]
    row["net_mtm"] = round(row["broker_mtm"] - charges["charges"], 2)
    return row


class ChargeRateStore:
    """Charge rates (one document); unset rates fall back to the defaults. NSE / BSE by default."""

    def __init__(self, db, collection=NSE_BSE_CHARGE_RATES_COLLECTION, defaults=NSE_BSE_DEFAULT_CHARGE_RATES):
        self.collection = db[collection]
        self.defaults = defaults

    def rates(self):
        stored = self.collection.find_one({"_id": "rates"}) or {}
        return {name: float(stored.get(name, default)) for name, default in self.defaults.items()}

    def status(self):
        stored = self.collection.find_one({"_id": "rates"}) or {}
        return {"rates": self.rates(), "defaults": self.defaults, "unit": "rupees per crore of turnover",
                "updated_at": stored.get("updated_at")}

    def set_rates(self, values):
        unknown = set(values) - set(self.defaults)
        if unknown:
            raise ChargeRateError(f"Unknown charge rate(s): {', '.join(sorted(unknown))}")
        for name, value in values.items():
            if value is None or float(value) < 0:
                raise ChargeRateError(f"{name} must be zero or more")
        self.collection.update_one({"_id": "rates"}, {"$set": {**{k: float(v) for k, v in values.items()},
                                                               "updated_at": datetime.now(timezone.utc)}}, upsert=True)
        return self.status()
