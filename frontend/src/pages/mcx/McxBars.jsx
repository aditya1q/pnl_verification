import { useState } from "react";
import { requestJson, uploadFile } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Input } from "@/components/ui/input";
import { useRemote } from "@/hooks/useRemote";
import ImportControl, { importBar } from "@/pages/backoffice/import-bars/ImportControl";
import { count, formatDay } from "@/utils/format";

// MCX Carry Forward: the broker's MCX Realised & Unrealised report of the C/F date, carried in at Close Rate.
function McxCarryForwardBar({ refreshKey, onImported }) {
  const { canWrite } = useAuth();
  const [asOf, setAsOf] = useState(""); // only for a file without a date of its own
  const status = useRemote((signal) => requestJson("/api/mcx/carry-forward", { signal }), [refreshKey]);
  async function importFile([file]) {
    const query = asOf ? `?${new URLSearchParams({ as_of: asOf })}` : "";
    const result = await uploadFile(`/api/mcx/carry-forward${query}`, file);
    onImported();
    return { message: `MCX C/F imported: ${count(result.open_positions)} open positions (${count(result.futures)} futures · ${count(result.options)} options) as of ${formatDay(result.as_of)}. Report totals and multipliers verified.` };
  }
  const row = (status.data || [])[0];
  return (
    <div className={importBar}>
      <span>
        {status.error ? `MCX Carry Forward unavailable: ${status.error}`
          : !status.data ? "Loading MCX Carry Forward…"
          : row
            ? <>MCX Carry Forward as of <strong>{formatDay(row.as_of)}</strong> (Close Rate) · {count(row.positions)} open positions{row.client ? ` · ${row.client}` : ""} · P&amp;L starts from the next day&apos;s MCX net position</>
            : "No MCX Carry Forward imported yet: import the MCX Realised & Unrealised report of the C/F date."}
      </span>
      {canWrite && (
        <div className="inline-flex flex-wrap items-center gap-2">
          <label className="inline-flex items-center gap-1.5" title="Needed only when the file has no date in it or in its name (e.g. a copied .txt).">
            C/F date
            <Input type="date" className="h-7 w-[140px] text-xs" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
          </label>
          <ImportControl label={row ? "Replace MCX C/F file" : "Import MCX C/F file"} accept=".xls,.xlsx,.txt,.csv,.tsv"
            title="Broker 'MCX Realised & Unrealised' report of the C/F date (Excel or CSV, e.g. MCX_MOP117_30-10-2026.XLS). Replaces the current MCX C/F."
            onFiles={importFile} />
        </div>
      )}
    </div>
  );
}

// Expiry settlement: an uploaded MCX bhavcopy, else the broker's last Close Rate up to expiry.
function McxBhavcopyBar({ refreshKey, onImported }) {
  const { canWrite } = useAuth();
  const status = useRemote((signal) => requestJson("/api/mcx/bhavcopy", { signal }), [refreshKey]);
  async function importFile(files) {
    const done = [];
    for (const file of files) {
      const result = await uploadFile("/api/mcx/bhavcopy", file);
      done.push(`${formatDay(result.date)}: ${count(result.settlements)} expiring contracts`);
    }
    onImported();
    return { message: `MCX bhavcopy imported · ${done.join(" · ")}` };
  }
  const rows = status.data || [];
  return (
    <div className={importBar}>
      <span>
        MCX expiry settlement: {rows.length
          ? <>MCX bhavcopy for {rows.slice(0, 4).map((r) => formatDay(r.date)).join(", ")}{rows.length > 4 ? ` +${rows.length - 4}` : ""}; other expiries use the broker&apos;s last Close Rate.</>
          : "the broker's last Close Rate up to expiry (no MCX bhavcopy uploaded; mcxindia.com blocks automatic download)."}
      </span>
      {canWrite && <ImportControl label="Upload MCX bhavcopy" accept=".csv,.txt,.xls,.xlsx" multiple
        title="Bhavcopy CSV from mcxindia.com (Market Data › Bhavcopy) for an expiry day" onFiles={importFile} />}
    </div>
  );
}

export default function McxBars({ refreshKey, onImported }) {
  return (
    <>
      <McxCarryForwardBar refreshKey={refreshKey} onImported={onImported} />
      <McxBhavcopyBar refreshKey={refreshKey} onImported={onImported} />
    </>
  );
}
