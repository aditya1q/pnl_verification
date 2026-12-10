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
    return { message: `MCX C/F imported: ${count(result.open_positions)} open positions (${count(result.futures)} futures · ${count(result.options)} options) as of ${formatDay(result.as_of)}. ${result.expired_on_cf_date ? ` ${count(result.expired_on_cf_date)} contracts expiring on the C/F date not carried.` : ""} Report totals verified.` };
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

// Daily MCX bhavcopy: the Close of every contract that day (closing price of the open positions) and
// the settlement price of contracts expiring that day. Without one, the broker's Close Rate is used.
function McxBhavcopyBar({ refreshKey, onImported }) {
  const { canWrite } = useAuth();
  const status = useRemote((signal) => requestJson("/api/mcx/bhavcopy", { signal }), [refreshKey]);
  async function importFile(files) {
    const done = [];
    for (const file of files) {
      const result = await uploadFile("/api/mcx/bhavcopy", file);
      done.push(`${formatDay(result.date)}: ${count(result.closes)} closing prices${result.settlements ? `, ${count(result.settlements)} expiring` : ""}`);
    }
    onImported();
    return { message: `MCX bhavcopy imported · ${done.join(" · ")}` };
  }
  const rows = status.data || [];
  return (
    <div className={importBar}>
      <span>
        MCX bhavcopy (closing prices): {rows.length
          ? <>{count(rows.length)} days, latest {formatDay(rows[0].date)}. Days without a bhavcopy use the broker&apos;s Close Rate.</>
          : "none yet. Upload each day's MCX bhavcopy (mcxindia.com › Market Data › Bhavcopy); until then the broker's Close Rate is used."}
      </span>
      {canWrite && <ImportControl label="Upload MCX bhavcopy" accept=".csv,.txt,.xls,.xlsx" multiple
        title="The day's bhavcopy CSV from mcxindia.com (Market Data › Bhavcopy); several days at once is fine" onFiles={importFile} />}
    </div>
  );
}

// Daily MCX R&U report: Close Rate of every open contract (the net position lists only traded ones),
// and a check of the open quantities against the broker's.
function McxRuBar({ refreshKey, onImported }) {
  const { canWrite } = useAuth();
  const status = useRemote((signal) => requestJson("/api/mcx/ru-closes", { signal }), [refreshKey]);
  async function importFile(files) {
    const done = [];
    for (const file of files) {
      const result = await uploadFile("/api/mcx/ru-closes", file);
      const check = result.check || {};
      done.push(`${formatDay(result.date)}: ${count(result.contracts)} close rates, open qty ${check.mismatches
        ? `differs on ${count(check.mismatches)} of ${count(check.checked)} contracts (e.g. ${check.examples.map((e) => `${e.contract}: broker ${count(e.broker)}, app ${count(e.app)}`).join("; ")})`
        : `matches on all ${count(check.checked)} contracts`}`);
    }
    onImported();
    return { message: `MCX R&U imported · ${done.join(" · ")}` };
  }
  const rows = status.data || [];
  return (
    <div className={importBar}>
      <span>
        MCX daily R&amp;U (close rates): {rows.length
          ? <>{count(rows.length)} days, latest {formatDay(rows[0].date)}. Upload each day&apos;s R&amp;U with its net position, so contracts not traded that day get that day&apos;s Close Rate.</>
          : "none yet. Upload each day's MCX Realised & Unrealised report with its net position, so contracts not traded that day get that day's Close Rate."}
      </span>
      {canWrite && <ImportControl label="Upload MCX R&U" accept=".xls,.xlsx,.csv,.txt,.tsv" multiple
        title="The day's MCX Realised & Unrealised report (e.g. MCX_MOP117_02-11-2026.csv); several days at once is fine" onFiles={importFile} />}
    </div>
  );
}

export default function McxBars({ refreshKey, onImported }) {
  return (
    <>
      <McxCarryForwardBar refreshKey={refreshKey} onImported={onImported} />
      <McxBhavcopyBar refreshKey={refreshKey} onImported={onImported} />
      <McxRuBar refreshKey={refreshKey} onImported={onImported} />
    </>
  );
}
