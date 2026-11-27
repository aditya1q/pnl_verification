import { useState } from "react";
import { Search } from "lucide-react";
import { requestJson, uploadFile } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import DataTable, { cellClass, TableSkeleton, totalClass } from "@/components/common/DataTable";
import EmptyState from "@/components/common/EmptyState";
import ErrorMessage from "@/components/common/ErrorMessage";
import ToneBadge from "@/components/common/ToneBadge";
import SortHeader from "@/components/table/SortHeader";
import { Input } from "@/components/ui/input";
import { TableCell, TableRow } from "@/components/ui/table";
import { useRemote } from "@/hooks/useRemote";
import { cn } from "@/lib/utils";
import ImportControl, { importBar } from "@/pages/backoffice/import-bars/ImportControl";
import { count, formatDay, money, pnlClass, price, quantity } from "@/utils/format";

// MCX Carry Forward tab: the open positions of the broker's MCX Realised & Unrealised
// report on the C/F date, carried in at the Close Rate. Kept apart from NSE / BSE.
const COLUMNS = [
  { key: "contract", label: "Contract" },
  { label: "Expiry" },
  { label: "Strike", align: "right" },
  { label: "Opt" },
  { key: "qty", label: "C/F Qty", align: "right" },
  { label: "Multiplier", align: "right" },
  { label: "Avg Cost", align: "right" },
  { key: "close_rate", label: "Close Rate", align: "right" },
  { key: "value", label: "C/F Value", align: "right" },
  { key: "unrealised_closing_pnl", label: "Unrealised P&L at Close", align: "right" },
];

function OptionBadge({ type }) {
  if (type === "FX") return <ToneBadge>FUT</ToneBadge>;
  return <ToneBadge tone={type === "CE" ? "call" : "put"}>{type}</ToneBadge>;
}

function CarryForwardBar({ status, canWrite, onImported }) {
  // Only needed for a file without a date of its own (e.g. a copied .txt without the title rows).
  const [asOf, setAsOf] = useState("");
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
            ? <>MCX Carry Forward as of <strong>{formatDay(row.as_of)}</strong> (Close Rate) · {count(row.positions)} open positions{row.client ? ` · ${row.client}` : ""}{row.source_file ? ` · ${row.source_file}` : ""}</>
            : "No MCX Carry Forward imported yet."}
      </span>
      {canWrite && (
        <div className="inline-flex flex-wrap items-center gap-2">
          <label className="inline-flex items-center gap-1.5" title="Needed only when the file has no date in it or in its name (e.g. a copied .txt).">
            C/F date
            <Input type="date" className="h-7 w-[140px] text-xs" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
          </label>
          <ImportControl label={row ? "Replace MCX C/F file" : "Import MCX C/F file"} accept=".xls,.xlsx,.txt,.csv,.tsv"
            title="Broker 'MCX Realised & Unrealised' report of the C/F date as Excel (.xls / .xlsx) or CSV, e.g. MCX_MOP117_30-10-2026.xlsx. Replaces the current MCX C/F."
            onFiles={importFile} />
        </div>
      )}
    </div>
  );
}

export default function McxCarryForward() {
  const { canWrite } = useAuth();
  const [refreshKey, setRefreshKey] = useState(0);
  const [searchText, setSearchText] = useState("");
  const [sort, setSort] = useState({ key: "contract", dir: "asc" });
  const status = useRemote((signal) => requestJson("/api/mcx/carry-forward", { signal }), [refreshKey]);
  const search = searchText.trim();
  const positions = useRemote((signal) => {
    const params = new URLSearchParams({ sort: sort.key, order: sort.dir });
    if (search) params.set("search", search);
    return requestJson(`/api/mcx/carry-forward/positions?${params}`, { signal });
  }, [refreshKey, sort.key, sort.dir, search]);

  const onSort = (key) => setSort((prev) => ({ key, dir: prev.key === key && prev.dir === "asc" ? "desc" : "asc" }));
  const header = COLUMNS.map((column) => <SortHeader key={column.label} column={column} sort={sort} onSort={onSort} />);
  const data = positions.data;
  const rows = data?.rows || [];

  let table;
  if (!data && !positions.error) table = <TableSkeleton header={header} columns={COLUMNS.length} />;
  else if (data && !rows.length) {
    table = <EmptyState title={search ? "No MCX positions match the search" : "No MCX Carry Forward yet"}>
      {search ? "Try another symbol, strike or CE / PE." : "Import the broker's MCX Realised & Unrealised report of the C/F date (e.g. MCX_MOP117_30-10-2026.XLS)."}
    </EmptyState>;
  } else if (data) {
    const totals = data.totals;
    table = (
      <DataTable header={header} loading={positions.loading} totals={<>
        <TableCell className={totalClass()}>Total · {count(data.total)} positions</TableCell>
        <TableCell className={totalClass()} colSpan={7} />
        <TableCell className={totalClass({ num: true })}>{money(totals.value)}</TableCell>
        <TableCell className={totalClass({ num: true, tone: pnlClass(totals.unrealised_closing_pnl) })}>{money(totals.unrealised_closing_pnl)}</TableCell>
      </>}>
        {rows.map((row) => (
          <TableRow key={`${row.symbol}|${row.expiry}|${row.strike}|${row.option_type}`}>
            <TableCell className={cellClass({ strong: true })}>{row.underlying} <span className="font-normal text-muted-foreground">{row.instrument_name}</span></TableCell>
            <TableCell className={cellClass()}>{row.expiry}</TableCell>
            <TableCell className={cellClass({ num: true })}>{row.option_type === "FX" ? "—" : price(row.strike_price)}</TableCell>
            <TableCell className={cellClass()}><OptionBadge type={row.option_type} /></TableCell>
            <TableCell className={cellClass({ num: true, strong: true, tone: pnlClass(row.qty) })}>{quantity(row.qty)}</TableCell>
            <TableCell className={cellClass({ num: true, muted: true })}>× {row.multiplier}</TableCell>
            <TableCell className={cellClass({ num: true })}>{price(row.avg_cost)}</TableCell>
            <TableCell className={cellClass({ num: true })}>{price(row.close_rate)}</TableCell>
            <TableCell className={cellClass({ num: true })}>{money(row.value)}</TableCell>
            <TableCell className={cellClass({ num: true, tone: pnlClass(row.unrealised_closing_pnl) })}>{money(row.unrealised_closing_pnl)}</TableCell>
          </TableRow>
        ))}
      </DataTable>
    );
  }

  return (
    <>
      <section className="flex shrink-0 flex-col gap-3 rounded-xl border bg-card p-3 shadow-card" aria-label="MCX Carry Forward controls">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[180px] flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
            <Input type="search" aria-label="Search MCX contracts" placeholder="Search commodity, strike, CE/PE…" className="h-8 pl-8 text-sm"
              value={searchText} onChange={(event) => setSearchText(event.target.value)} />
          </div>
        </div>
        <CarryForwardBar status={status} canWrite={canWrite} onImported={() => setRefreshKey((v) => v + 1)} />
      </section>
      <section className={cn("flex min-h-[320px] flex-col gap-3 sm:min-h-0 sm:flex-1")}>
        <ErrorMessage>{positions.error}</ErrorMessage>
        {table}
      </section>
    </>
  );
}
