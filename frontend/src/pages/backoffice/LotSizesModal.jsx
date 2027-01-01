import { useEffect, useState } from "react";
import { postJson, requestJson } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import ErrorMessage from "@/components/common/ErrorMessage";
import Spinner from "@/components/common/Spinner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { quantity } from "@/utils/format";

const SOURCE = {
  SEED: "MCX contract spec",
  MANUAL: "set by hand",
  NET_POSITION: "learned from a net position",
  BHAVCOPY: "learned from a bhavcopy",
};

// The MCX contract master: lot size of every commodity, and a form to add / change one. Calls onSaved() after a change.
export default function LotSizesModal({ open, onClose, onSaved }) {
  const { canWrite } = useAuth();
  const [rows, setRows] = useState(null);
  const [search, setSearch] = useState("");
  const [underlying, setUnderlying] = useState("");
  const [lot, setLot] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = () => requestJson("/api/mcx/lot-sizes").then(setRows).catch((err) => setError(err.message));
  useEffect(() => {
    if (!open) return;
    setError(""); setBusy(false); setRows(null); setSearch(""); setUnderlying(""); setLot("");
    load();
  }, [open]);

  async function save(event) {
    event.preventDefault();
    const value = Number(lot);
    if (!underlying.trim() || String(lot).trim() === "" || !Number.isFinite(value) || value < 0) { setError("Give the commodity and a lot size (0 removes a hand-set one)."); return; }
    setBusy(true); setError("");
    try {
      await postJson("/api/mcx/lot-sizes", { underlying: underlying.trim().toUpperCase(), lot_size: value });
      setUnderlying(""); setLot("");
      await load();
      onSaved();
    } catch (err) {
      setError(err.message || "Unable to save the lot size.");
    } finally {
      setBusy(false);
    }
  }

  const shown = (rows || []).filter((r) => r.underlying.includes(search.trim().toUpperCase()));

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-lg" showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>MCX lot sizes</DialogTitle>
          <DialogDescription>
            Quantity of one lot in the unit the price is quoted in (GOLD: 1 kg quoted per 10 g = 100). A commodity MCX newly
            launches is learned automatically from the first net position with an open position in it (MTM = Net Value + Net
            Qty × ClosRate × lot size) or from an MCX bhavcopy; it can also be set here. A file that contradicts a known lot
            size is refused.
          </DialogDescription>
        </DialogHeader>
        <Input placeholder="Search commodity" className="h-8 text-sm" value={search} onChange={(e) => setSearch(e.target.value)} />
        {rows ? (
          <div className="max-h-72 overflow-auto rounded-lg border">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-muted text-xs uppercase text-muted-foreground">
                <tr><th className="px-3 py-1.5 text-left">Commodity</th><th className="px-3 py-1.5 text-right">Lot size</th><th className="px-3 py-1.5 text-left">Source</th></tr>
              </thead>
              <tbody className="divide-y">
                {shown.map((r) => (
                  <tr key={r.underlying} className={canWrite ? "cursor-pointer hover:bg-accent" : ""}
                    onClick={() => { if (canWrite) { setUnderlying(r.underlying); setLot(String(r.lot_size)); } }}>
                    <td className="px-3 py-1.5 font-medium">{r.underlying}</td>
                    <td className="px-3 py-1.5 text-right tabular-nums">{quantity(r.lot_size)}</td>
                    <td className="px-3 py-1.5 text-xs text-muted-foreground" title={r.source_file || ""}>
                      {SOURCE[r.source] || r.source}{r.source !== "SEED" && r.seed != null && r.seed !== r.lot_size ? ` (spec ${quantity(r.seed)})` : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : !error && <div className="flex justify-center p-4"><Spinner /></div>}
        {canWrite && (
          <form onSubmit={save} className="flex items-center gap-2">
            <Input placeholder="Commodity, e.g. NATGASLITE" className="h-8 text-sm" value={underlying} disabled={busy}
              onChange={(e) => setUnderlying(e.target.value)} aria-label="Commodity" />
            <Input type="number" min="0" step="any" placeholder="Lot size" className="h-8 w-28 text-right text-sm tabular-nums"
              value={lot} disabled={busy} onChange={(e) => setLot(e.target.value)} aria-label="Lot size" />
            <Button type="submit" size="sm" disabled={busy}>{busy ? <Spinner /> : "Save"}</Button>
          </form>
        )}
        <ErrorMessage>{error}</ErrorMessage>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
