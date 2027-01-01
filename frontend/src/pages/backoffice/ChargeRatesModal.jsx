import { useEffect, useState } from "react";
import { postJson, requestJson } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import ErrorMessage from "@/components/common/ErrorMessage";
import Spinner from "@/components/common/Spinner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

// [label, futures rate, options rate]; rupees per crore of turnover (option turnover = premium).
const rowsFor = (mcx) => [
  mcx ? ["CTT (sell side)", "ctt_fut_sell", "ctt_opt_sell"] : ["STT (sell side)", "stt_fut_sell", "stt_opt_sell"],
  ["Stamp duty (buy side)", "stamp_fut_buy", "stamp_opt_buy"],
  ...(mcx ? [["Exchange charges (both sides)", "toc_fut", "toc_opt"]]
    : [["NSE exchange charges (both sides)", "toc_fut", "toc_opt"], ["BSE exchange charges (both sides)", "toc_fut_bse", "toc_opt_bse"]]),
  ["SEBI fee (both sides)", "sebi_fut", "sebi_opt"],
];

// View / edit the charge rates of MCX (`mcx`) or NSE / BSE. Calls onSaved() after a change.
export default function ChargeRatesModal({ mcx, open, onClose, onSaved }) {
  const endpoint = mcx ? "/api/mcx/charge-rates" : "/api/backoffice/charge-rates";
  const { canWrite } = useAuth();
  const [rates, setRates] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setError(""); setBusy(false); setRates(null);
    requestJson(endpoint).then((r) => setRates(r.rates)).catch((err) => setError(err.message));
  }, [open, endpoint]);

  const field = (name) => (
    <Input type="number" min="0" step="any" className="h-8 text-right tabular-nums" aria-label={name}
      value={rates?.[name] ?? ""} disabled={!canWrite || busy}
      onChange={(event) => setRates((prev) => ({ ...prev, [name]: event.target.value }))} />
  );

  async function handleSubmit(event) {
    event.preventDefault();
    const values = Object.fromEntries(Object.entries(rates).map(([k, v]) => [k, Number(v)]));
    if (Object.values(rates).some((v) => String(v).trim() === "")) { setError("Fill in every rate (0 for none)."); return; }
    if (Object.values(values).some((v) => !Number.isFinite(v) || v < 0)) { setError("Rates must be zero or more."); return; }
    setBusy(true); setError("");
    try {
      await postJson(endpoint, { rates: values });
      onSaved(); onClose();
    } catch (err) {
      setError(err.message || "Unable to save the rates.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-lg" showCloseButton={!busy}>
        <form onSubmit={handleSubmit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{mcx ? "MCX" : "NSE / BSE"} charge rates</DialogTitle>
            <DialogDescription>
              Rupees per crore of turnover; option turnover is the premium. GST is charged on exchange charges + SEBI fee.
              {mcx ? " Options devolved ITM into futures at expiry (once the day's trades are loaded): CTT on the intrinsic value of long positions (exercise CTT) and the SEBI fee on strike × qty of long and short positions; the futures they become pay CTT on the sell side only. Delivery allocations pay exchange charges + SEBI only; futures expiry carries no charges."
                : " Options settled ITM at expiry: STT on the intrinsic value of long positions (exercise STT) and the SEBI fee on strike × qty of long and short positions; futures expiry carries no charges."}
              {" "}Changing a rate recalculates every day.
            </DialogDescription>
          </DialogHeader>
          {rates ? (
            <div className="grid grid-cols-[1fr_7rem_7rem] items-center gap-2 text-sm">
              <span />
              <span className="text-right text-xs font-medium uppercase text-muted-foreground">Futures</span>
              <span className="text-right text-xs font-medium uppercase text-muted-foreground">Options</span>
              {rowsFor(mcx).map(([label, fut, opt]) => (
                <div key={label} className="contents">
                  <span>{label}</span>{field(fut)}{field(opt)}
                </div>
              ))}
              <span>{mcx ? "CTT" : "STT"} on exercised ITM options</span><span />{field(mcx ? "ctt_exercise" : "stt_exercise")}
              <span>GST %</span>{field("gst_pct")}<span />
            </div>
          ) : !error && <div className="flex justify-center p-4"><Spinner /></div>}
          <ErrorMessage>{error}</ErrorMessage>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{canWrite ? "Cancel" : "Close"}</Button>
            {canWrite && <Button type="submit" disabled={busy || !rates}>{busy ? <><Spinner /> Saving…</> : "Save rates"}</Button>}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
