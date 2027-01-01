import { useEffect, useState } from "react";
import { FileUp } from "lucide-react";
import { uploadFile } from "@/api/client";
import ErrorMessage from "@/components/common/ErrorMessage";
import Spinner from "@/components/common/Spinner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { count, formatDay, money } from "@/utils/format";

// HKKR Carry Forward upload: its "Arbitrager Statement" .xlsx, one file per exchange (NSE, BSE or MCX).
// The statement of day D lists the positions brought forward into D, so the C/F date is the day before D.
export default function CfUploadModal({ open, mcx, onClose, onImported }) {
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);

  useEffect(() => { if (open) { setFile(null); setError(""); setBusy(false); setResult(null); } }, [open]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (!file) { setError("Choose the HKKR statement file."); return; }
    setBusy(true); setError("");
    try {
      const imported = await uploadFile(mcx ? "/api/mcx/carry-forward" : "/api/backoffice/carry-forward", file);
      setResult(imported); setFile(null);
      onImported(imported);
    } catch (err) {
      setError(err.message || "Unable to import the file.");
    } finally {
      setBusy(false);
    }
  }

  const exchanges = result ? Object.entries(result.by_exchange || {}).map(([ex, n]) => `${ex} ${count(n)}`).join(" · ") : "";
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-md" showCloseButton={!busy}>
        <form onSubmit={handleSubmit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Upload C/F · HKKR {mcx ? "MCX" : "NSE / BSE"}</DialogTitle>
            <DialogDescription>
              HKKR's Arbitrager Statement (.xlsx){mcx ? "" : ", one file per exchange: upload the NSE and the BSE statement one after the other"}.
              The statement of a day lists the positions brought forward into it, so the C/F is dated the day before and the P&amp;L starts from that day's net position.
              Replaces the current C/F of {mcx ? "MCX" : "the statement's exchange"}.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor="cf-file">Statement file</Label>
            <label htmlFor="cf-file"
              className={cn("flex cursor-pointer items-center gap-3 rounded-lg border border-dashed p-4 transition-colors hover:bg-accent",
                file ? "border-primary/40 bg-accent" : "bg-muted/40")}>
              <input id="cf-file" type="file" accept=".xlsx" className="sr-only"
                onChange={(event) => { const picked = event.target.files?.[0] || null; event.target.value = ""; setFile(picked); setResult(null); }} />
              <span className="grid size-9 shrink-0 place-items-center rounded-md bg-primary/10 text-primary"><FileUp className="size-5" /></span>
              <span className="flex min-w-0 flex-col">
                <span className="truncate text-sm font-medium">{file ? file.name : "Choose statement file"}</span>
                <span className="text-xs text-muted-foreground">{file ? `${(file.size / 1024).toFixed(1)} KB` : mcx ? "e.g. mcx carry 25112026.xlsx" : "e.g. 10412_nse_25112026.xlsx or 10412_bse_25112026.xlsx"}</span>
              </span>
            </label>
          </div>
          {result && (
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-sm">
              <p className="font-medium">C/F imported: {count(result.open_positions)} open positions ({exchanges}) as of {formatDay(result.as_of)}.</p>
              <p className="mt-1 text-xs text-muted-foreground">
                Statement of {formatDay(result.statement_date)}{result.client ? ` · ${result.client}` : ""} · every row and the report totals verified.
                {result.statement_pnl != null && <> HKKR's {formatDay(result.statement_date)} P&amp;L on these positions: {money(result.statement_pnl)}.</>}
              </p>
            </div>
          )}
          <ErrorMessage>{error}</ErrorMessage>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{result ? "Close" : "Cancel"}</Button>
            <Button type="submit" disabled={busy || !file}>{busy ? <><Spinner /> Importing…</> : "Import C/F"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
