import { useEffect, useState } from "react";
import { CheckCircle2, FileUp } from "lucide-react";
import { uploadFile } from "@/api/client";
import ErrorMessage from "@/components/common/ErrorMessage";
import Spinner from "@/components/common/Spinner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { brokerLabel, useBroker } from "@/hooks/useBroker";
import { cn } from "@/lib/utils";
import { formatDate, lossText, money, pnlClass, quantity } from "@/utils/format";

// Upload dialog for one day's MCX Clientwise Net Position. Calls onImported(result) on success.
export function McxUploadModal({ open, onClose, onImported }) {
  const [broker] = useBroker();
  const [file, setFile] = useState(null);
  const [asOf, setAsOf] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => { if (open) { setFile(null); setAsOf(""); setError(""); setBusy(false); } }, [open]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (!file) { setError("Choose the day's MCX net position."); return; }
    setBusy(true); setError("");
    try {
      const query = asOf ? `?${new URLSearchParams({ as_of: asOf })}` : "";
      onImported(await uploadFile(`/api/mcx/net-positions${query}`, file));
    } catch (err) {
      setError(err.message || "Unable to import the file.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-md" showCloseButton={!busy}>
        <form onSubmit={handleSubmit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Upload MCX net position · {brokerLabel(broker)}</DialogTitle>
            <DialogDescription>The broker's MCX Clientwise Net Position for one day (the day's buys and sales per contract). The date is read from the file.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor="mcx-file">Report file</Label>
            <label htmlFor="mcx-file"
              className={cn("flex cursor-pointer items-center gap-3 rounded-lg border border-dashed p-4 transition-colors hover:bg-accent",
                file ? "border-primary/40 bg-accent" : "bg-muted/40")}>
              <input id="mcx-file" type="file" accept=".xls,.xlsx,.txt,.csv,.tsv" className="sr-only"
                onChange={(event) => { const picked = event.target.files?.[0] || null; event.target.value = ""; setFile(picked); }} />
              <span className="grid size-9 shrink-0 place-items-center rounded-md bg-primary/10 text-primary"><FileUp className="size-5" /></span>
              <span className="flex min-w-0 flex-col">
                <span className="truncate text-sm font-medium">{file ? file.name : "Choose MCX net position"}</span>
                <span className="text-xs text-muted-foreground">{file ? `${(file.size / 1024).toFixed(1)} KB` : broker === "HKKR" ? "HKKR .xlsx, e.g. 01122026_MCX_NP.xlsx" : "TXT, Excel or CSV, e.g. NETPOSS25112026_MCX_B-117.txt"}</span>
              </span>
            </label>
            <Label htmlFor="mcx-date" className="mt-1">Report date <span className="font-normal text-muted-foreground">(only if the file has no date)</span></Label>
            <Input id="mcx-date" type="date" className="h-8 w-[160px] text-sm" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
            <p className="text-xs text-muted-foreground">Upload the report of every trading day after the MCX C/F: a missing day leaves its trades out of the P&amp;L. Re-uploading a day replaces it. Days on or before the MCX C/F date are refused.</p>
          </div>
          <ErrorMessage>{error}</ErrorMessage>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={busy || !file}>{busy ? <><Spinner /> Importing…</> : "Import file"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// Upload dialog for MCX bhavcopies (one or many days): each day's Close of every contract, so open
// contracts not traded that day are valued at that day's price. Calls onImported() after any import.
export function McxBhavcopyModal(props) {
  return (
    <McxFilesModal {...props} url="/api/mcx/bhavcopy" id="mcx-bhav-file" title="Upload MCX bhavcopy" choose="Choose MCX bhavcopy"
      description="MCX bhavcopy for one or more days (e.g. Bhavcopy_MCX_CO_0_0_0_20261102_F_0000.csv). Its closing price values open contracts the broker gave no closing price for that day. The date is read from the file."
      summarize={(r) => [
        `${quantity(r.closes)} closing prices${r.settlements ? ` · ${quantity(r.settlements)} expiring` : ""}`,
        ...Object.entries(r.new_lot_sizes || {}).map(([u, lot]) => `new ${u}: lot ${quantity(lot)}`),
        ...Object.entries(r.lot_size_mismatch || {}).map(([u, m]) => `check ${u} lot size (${quantity(m.lot_size)})`),
      ].join(" · ")} />
  );
}

// Upload dialog for the broker's MCX Realised & Unrealised report (e.g. MCX_MOP117_30-11-2026.XLS): the
// broker's Close Rate of every open contract that day, which wins over the bhavcopy, and a check of the
// app's open quantities against the broker's.
export function McxRuModal(props) {
  return (
    <McxFilesModal {...props} url="/api/mcx/ru-closes" id="mcx-ru-file" title="Upload broker MCX R&U" choose="Choose MCX R&U report"
      description="The broker's MCX Realised & Unrealised report for one or more days (e.g. MCX_MOP117_30-11-2026.XLS). Its Close Rates are used before the bhavcopy, and open quantities are checked against the broker's. The date is the report's end date."
      summarize={(r) => `${quantity(r.open_positions ?? r.contracts)} broker closes${r.check ? ` · qty ${r.check.mismatches ? `${quantity(r.check.mismatches)} mismatches` : "matches"}` : ""}`} />
  );
}

// Upload dialog for option expiry days' MCX trade-wise files (e.g. MCX_B-117_20112026.csv): the ITM options
// still open at expiry (net position minus the exchange trades) devolve into futures at that day's close.
export function McxTradeFileModal(props) {
  return (
    <McxFilesModal {...props} url="/api/mcx/devolvements/trade-file" id="mcx-trade-file" title="Upload expiry-day trade file" choose="Choose MCX trade file"
      description="The trade-wise MCX file of an option expiry day (e.g. MCX_B-117_20112026.csv), uploaded after that day's net position. ITM options open at expiry are converted into futures at the day's futures close, as the broker books them. The date is read from the file."
      summarize={(r) => r.devolved?.length ? r.devolved.map((d) => `${d.contract} ${d.buy_lots ? `+${d.buy_lots}` : ""}${d.sell_lots ? ` -${d.sell_lots}` : ""} lots`).join(" · ") : (r.note || "no ITM option open at expiry")} />
  );
}

function McxFilesModal({ open, onClose, onImported, url, id, title, description, choose, summarize }) {
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState([]);

  useEffect(() => { if (open) { setFiles([]); setError(""); setBusy(false); setDone([]); } }, [open]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (!files.length) { setError("Choose the file(s)."); return; }
    setBusy(true); setError("");
    const imported = [];
    try {
      for (const file of files) {
        try {
          imported.push({ name: file.name, ...(await uploadFile(url, file)) });
        } catch (err) {
          imported.push({ name: file.name, error: err.message || "Unable to import the file." });
        }
      }
    } finally {
      setDone(imported); setFiles([]); setBusy(false);
      if (imported.some((r) => !r.error)) onImported();
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-md" showCloseButton={!busy}>
        <form onSubmit={handleSubmit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{description}</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor={id}>Files</Label>
            <label htmlFor={id}
              className={cn("flex cursor-pointer items-center gap-3 rounded-lg border border-dashed p-4 transition-colors hover:bg-accent",
                files.length ? "border-primary/40 bg-accent" : "bg-muted/40")}>
              <input id={id} type="file" multiple accept=".csv,.txt,.xls,.xlsx" className="sr-only"
                onChange={(event) => { const picked = Array.from(event.target.files || []); event.target.value = ""; setFiles(picked); }} />
              <span className="grid size-9 shrink-0 place-items-center rounded-md bg-primary/10 text-primary"><FileUp className="size-5" /></span>
              <span className="flex min-w-0 flex-col">
                <span className="truncate text-sm font-medium">{files.length ? (files.length === 1 ? files[0].name : `${files.length} files`) : choose}</span>
                <span className="text-xs text-muted-foreground">Several days at once is fine. Re-uploading a day replaces it.</span>
              </span>
            </label>
          </div>
          {done.length > 0 && (
            <div className="max-h-48 divide-y overflow-auto rounded-lg border">
              {done.map((r) => (
                <Detail key={r.name} label={r.error ? r.name : formatDate(r.date)} warn={Boolean(r.error)}>
                  {r.error || summarize(r)}
                </Detail>
              ))}
            </div>
          )}
          <ErrorMessage>{error}</ErrorMessage>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>{done.length ? "Close" : "Cancel"}</Button>
            <Button type="submit" disabled={busy || !files.length}>{busy ? <><Spinner /> Importing…</> : "Import"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Detail({ label, children, warn = false, tone = "" }) {
  return (
    <div className="flex justify-between gap-4 px-3 py-2 text-sm">
      <span className={cn("text-muted-foreground", warn && lossText)}>{label}</span>
      <span className={cn("text-right font-medium", warn && lossText, tone)}>{children}</span>
    </div>
  );
}

// Summary shown after an MCX day is imported. Hidden while `result` is null.
export function McxUploadResultModal({ result, onClose }) {
  const gaps = result?.missing_days || [];
  const totals = result?.totals || {};
  const charges = result?.charges || {};
  return (
    <Dialog open={Boolean(result)} onOpenChange={(next) => { if (!next) onClose(); }}>
      <DialogContent className="sm:max-w-md">
        {result && (
          <>
            <DialogHeader className="items-center text-center">
              <div className="mb-1 grid size-11 place-items-center rounded-full bg-emerald-50 text-emerald-600 dark:bg-emerald-950/60 dark:text-emerald-300"><CheckCircle2 className="size-6" /></div>
              <DialogTitle>MCX net position imported</DialogTitle>
              <DialogDescription>Rows, Client Total and lot sizes were checked against the report.</DialogDescription>
            </DialogHeader>
            <div className="divide-y rounded-lg border">
              <Detail label="Date">{formatDate(result.date)}</Detail>
              {result.client && <Detail label="Client">{result.client}</Detail>}
              <Detail label="Contracts">{quantity(result.contracts)} · {quantity(result.open_positions)} with net qty</Detail>
              <Detail label="Buy value">{money(totals.buy_value)} · qty {quantity(totals.buy_qty)}</Detail>
              <Detail label="Sale value">{money(totals.sell_value)} · qty {quantity(totals.sell_qty)}</Detail>
              <Detail label="MTM of the day's trades" tone={pnlClass(totals.mtm)}>{money(totals.mtm)}</Detail>
              {charges.stamp_duty != null && <Detail label="Stamp duty">{money(charges.stamp_duty)}</Detail>}
              {Object.keys(result.new_lot_sizes || {}).length > 0 && (
                <Detail label="New commodity">{Object.entries(result.new_lot_sizes).map(([u, lot]) => `${u}: lot size ${quantity(lot)} (from its MTM)`).join(" · ")}</Detail>
              )}
              {(result.lot_size_pending || []).length > 0 && (
                <Detail label="Lot size not known yet" warn>{result.lot_size_pending.join(", ")}: only squared-off trades, so the P&amp;L is right; set it under MCX lot sizes when known</Detail>
              )}
              {gaps.length > 0 && (
                <Detail label="No report for" warn>{gaps.map(formatDate).join(", ")} (upload, unless a holiday: those days&apos; trades are missing from the P&amp;L)</Detail>
              )}
            </div>
            <DialogFooter><Button className="w-full sm:w-auto" onClick={onClose}>Done</Button></DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
