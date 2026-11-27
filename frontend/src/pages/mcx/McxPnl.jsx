import { useState } from "react";
import { CalendarDays, CalendarRange, Layers } from "lucide-react";
import { requestJson, uploadFile } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import DataTable, { cellClass, TableSkeleton } from "@/components/common/DataTable";
import EmptyState from "@/components/common/EmptyState";
import ErrorMessage from "@/components/common/ErrorMessage";
import ToneBadge from "@/components/common/ToneBadge";
import Pager from "@/components/table/Pager";
import SortHeader, { toggleSort } from "@/components/table/SortHeader";
import { Input } from "@/components/ui/input";
import { TableCell, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useRemote } from "@/hooks/useRemote";
import { cn } from "@/lib/utils";
import { PAGE_SIZE, POSITION_COLUMNS } from "@/pages/backoffice/columns";
import DailyTable from "@/pages/backoffice/DailyTable";
import ImportControl, { importBar } from "@/pages/backoffice/import-bars/ImportControl";
import MonthlyTable from "@/pages/backoffice/MonthlyTable";
import SummaryCards from "@/pages/backoffice/SummaryCards";
import { count, formatDay, money, pnlClass, price } from "@/utils/format";

// MCX P&L by the same engine and screens as NSE / BSE Backoffice P&L: the C/F at Close Rate,
// day-lots squared off FIFO, open positions marked to the Close Rate and settled on expiry
// (MCX bhavcopy, else the broker's expiry-day Close Rate). Quantities are in price units
// (report qty x commodity multiplier), so that value = qty x price.
const TABS = [
  { value: "daily", label: "Day-wise P&L", icon: CalendarDays },
  { value: "monthly", label: "Month-wise P&L", icon: CalendarRange },
  { value: "positions", label: "Open positions", icon: Layers },
];
const HINTS = {
  daily: "Same method as NSE / BSE: C/F and carried positions square off first, then average price. Day P&L = realized + change in unrealized. Qty in price units (lots × lot size).",
  monthly: "Month P&L = realized in the month + change in unrealized. The cycle starts from the MCX C/F at Close Rate.",
  positions: "Open quantity (price units) marked to the latest Close Rate.",
};

function useReport(path, active, range, sort, page, refreshKey) {
  return useRemote(active ? (signal) => {
    const params = new URLSearchParams({ sort: sort.key, order: sort.dir, limit: String(PAGE_SIZE), skip: String(page * PAGE_SIZE) });
    if (range.from) params.set("date_from", range.from);
    if (range.to) params.set("date_to", range.to);
    return requestJson(`${path}?${params}`, { signal });
  } : null, [active, range.from, range.to, sort.key, sort.dir, page, refreshKey]);
}

function BhavcopyBar({ canWrite, onImported, refreshKey }) {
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
        Expiry settlement: {rows.length
          ? <>MCX bhavcopy for {rows.slice(0, 4).map((r) => formatDay(r.date)).join(", ")}{rows.length > 4 ? ` +${rows.length - 4}` : ""}; other expiries use the broker's expiry-day Close Rate.</>
          : "the broker's expiry-day Close Rate (no MCX bhavcopy uploaded). mcxindia.com blocks automatic download; upload the expiry day's bhavcopy CSV to settle at the exchange price."}
      </span>
      {canWrite && <ImportControl label="Upload MCX bhavcopy" accept=".csv,.txt,.xls,.xlsx" multiple
        title="Bhavcopy CSV from mcxindia.com (Market Data › Bhavcopy) for an expiry day" onFiles={importFile} />}
    </div>
  );
}

function PositionsTable({ range, refreshKey }) {
  const [sort, setSort] = useState({ key: "unrealized_pnl", dir: "asc" });
  const [page, setPage] = useState(0);
  const positions = useReport("/api/mcx/backoffice/positions", true, range, sort, page, refreshKey);
  const header = POSITION_COLUMNS.map((c) => <SortHeader key={c.label} column={c} sort={sort} onSort={toggleSort(setSort, setPage)} />);
  const data = positions.data;
  if (positions.error) return <ErrorMessage>{positions.error}</ErrorMessage>;
  if (!data) return <TableSkeleton header={header} columns={POSITION_COLUMNS.length} />;
  if (!data.rows.length) return <EmptyState title="No open MCX positions">{data.as_of ? `Nothing open at ${formatDay(data.as_of)}.` : "Import the MCX C/F first."}</EmptyState>;
  const s = data.summary;
  return (
    <>
      <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 px-1 text-xs text-muted-foreground">
        <span>As of <strong className="text-foreground">{formatDay(data.as_of)}</strong> (end of day)</span>
        <span>{count(s.open_positions)} open positions</span>
        <span>Unrealized <strong className={cn("tabular-nums text-foreground", pnlClass(s.unrealized_pnl))}>{money(s.unrealized_pnl)}</strong></span>
        {s.stale_ltp > 0 && <ToneBadge tone="warn">{s.stale_ltp} priced before {formatDay(data.as_of)}</ToneBadge>}
      </div>
      <DataTable header={header} loading={positions.loading}
        footer={<Pager page={page} total={data.total} pageSize={PAGE_SIZE} loading={positions.loading} onPage={setPage} label="open positions" />}>
        {data.rows.map((row) => (
          <TableRow key={`${row.symbol}|${row.expiry}|${row.strike}|${row.option_type}`}>
            <TableCell className={cellClass()}>
              <span className="font-semibold">{row.underlying}</span> <span className="text-muted-foreground">{row.expiry}{row.option_type !== "FX" ? ` ${row.strike} ${row.option_type}` : " FUT"}</span>
            </TableCell>
            <TableCell className={cellClass()}><ToneBadge tone={row.side === "LONG" ? "long" : "short"}>{row.side}</ToneBadge></TableCell>
            <TableCell className={cellClass({ num: true, strong: true })}>{count(row.open_qty)}</TableCell>
            <TableCell className={cellClass({ num: true })}>{price(row.avg_price)}</TableCell>
            <TableCell className={cellClass({ num: true, strong: true })}>{price(row.ltp)}</TableCell>
            <TableCell className={cellClass({ muted: true })}>{row.ltp_source === "BROKER_CLOSE" ? `Close ${formatDay(row.ltp_date)}` : row.ltp_source === "CF_CLOSE" ? "C/F close" : row.ltp_source || "—"}</TableCell>
            <TableCell className={cellClass({ num: true, strong: true, tone: pnlClass(row.unrealized_pnl) })}>{money(row.unrealized_pnl)}</TableCell>
          </TableRow>
        ))}
      </DataTable>
    </>
  );
}

export default function McxPnl({ refreshKey: outerKey }) {
  const { canWrite } = useAuth();
  const [tab, setTab] = useState("daily");
  const [range, setRange] = useState({ from: "", to: "" });
  const [localKey, setLocalKey] = useState(0);
  const [dailySort, setDailySort] = useState({ key: "date", dir: "desc" });
  const [dailyPage, setDailyPage] = useState(0);
  const [monthSort, setMonthSort] = useState({ key: "month", dir: "desc" });
  const [monthPage, setMonthPage] = useState(0);
  const refreshKey = `${outerKey}|${localKey}`;

  const summary = useRemote((signal) => {
    const params = new URLSearchParams();
    if (range.from) params.set("date_from", range.from);
    if (range.to) params.set("date_to", range.to);
    return requestJson(`/api/mcx/backoffice/summary?${params}`, { signal });
  }, [range.from, range.to, refreshKey]);
  const daily = useReport("/api/mcx/backoffice/daily", tab === "daily", range, dailySort, dailyPage, refreshKey);
  const monthly = useReport("/api/mcx/backoffice/monthly", tab === "monthly", range, monthSort, monthPage, refreshKey);
  const changeRange = (name, value) => { setRange((prev) => ({ ...prev, [name]: value })); setDailyPage(0); setMonthPage(0); };

  return (
    <section className="flex flex-col gap-3 sm:min-h-0 sm:flex-1 sm:overflow-hidden" aria-label="MCX P&L">
      <div className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border bg-card p-3 text-xs shadow-card">
        <label className="inline-flex items-center gap-1.5">From
          <Input type="date" className="h-8 w-[150px] text-sm" value={range.from} onChange={(e) => changeRange("from", e.target.value)} />
        </label>
        <label className="inline-flex items-center gap-1.5">To
          <Input type="date" className="h-8 w-[150px] text-sm" value={range.to} onChange={(e) => changeRange("to", e.target.value)} />
        </label>
        {(range.from || range.to) && (
          <button type="button" className="cursor-pointer text-muted-foreground underline-offset-2 hover:underline" onClick={() => setRange({ from: "", to: "" })}>Clear</button>
        )}
      </div>
      <BhavcopyBar canWrite={canWrite} refreshKey={refreshKey} onImported={() => setLocalKey((v) => v + 1)} />
      <ErrorMessage>{summary.error}</ErrorMessage>
      <SummaryCards summary={summary.data} loading={summary.loading} />
      <Tabs value={tab} onValueChange={setTab} className="flex min-h-[320px] flex-col gap-3 sm:min-h-0 sm:flex-1 sm:overflow-hidden">
        <div className="flex shrink-0 flex-wrap items-center gap-3">
          <TabsList>
            {TABS.map(({ value, label, icon: Icon }) => (
              <TabsTrigger key={value} value={value} className="px-3 text-xs"><Icon /> {label}</TabsTrigger>
            ))}
          </TabsList>
          <span className="text-xs text-muted-foreground">{HINTS[tab]}</span>
        </div>
        {tab === "positions" ? (
          <PositionsTable range={range} refreshKey={refreshKey} />
        ) : tab === "monthly" ? (
          <MonthlyTable monthly={monthly} summary={summary.data} sort={monthSort} setSort={setMonthSort} page={monthPage} setPage={setMonthPage} />
        ) : (
          <DailyTable daily={daily} summary={summary.data} sort={dailySort} setSort={setDailySort} page={dailyPage} setPage={setDailyPage} />
        )}
      </Tabs>
    </section>
  );
}
