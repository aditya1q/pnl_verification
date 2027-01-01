import { useDeferredValue, useEffect, useMemo, useState } from "react";
import { Search } from "lucide-react";
import { requestJson } from "@/api/client";
import DataTable, { cellClass, headClass, TableSkeleton } from "@/components/common/DataTable";
import EmptyState from "@/components/common/EmptyState";
import ErrorMessage from "@/components/common/ErrorMessage";
import SegmentedControl from "@/components/common/SegmentedControl";
import ToneBadge from "@/components/common/ToneBadge";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { TableCell, TableHead, TableRow } from "@/components/ui/table";
import { BROKERS, brokerLabel } from "@/hooks/useBroker";
import { readHashParams, VIEWS, writeHashParams } from "@/hooks/useHashView";
import { cn } from "@/lib/utils";
import { dateString, MONTH_NAMES, today } from "@/utils/dates";
import { formatDate, money, pnlClass, quantity } from "@/utils/format";

const EXCHANGES = [{ value: "NSE", label: "NSE" }, { value: "BSE", label: "BSE" }, { value: "MCX", label: "MCX" }];
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const [FIRST, SECOND] = BROKERS.map((b) => b.value);
const BROKER_DOT = { [FIRST]: "bg-indigo-500", [SECOND]: "bg-amber-500" };

// Net position columns, each cell showing Motilal over HKKR (and the difference when they differ).
const FIELDS = [
  { key: "buy_qty", label: "Buy qty", format: quantity },
  { key: "buy_value", label: "Buy value", format: money },
  { key: "sell_qty", label: "Sale qty", format: quantity },
  { key: "sell_value", label: "Sale value", format: money },
  { key: "net_qty", label: "Net qty", format: quantity },
  { key: "net_value", label: "Net value", format: money },
  { key: "close_rate", label: "Close rate", format: money },
  { key: "mtm", label: "MTM (broker column)", format: money },
];

const PNL_ROWS = [
  { key: "buy_value", label: "Buy value", format: money },
  { key: "sell_value", label: "Sale value", format: money },
  { key: "realized_pnl", label: "Realised P&L", format: money, pnl: true },
  { key: "unrealized_pnl", label: "Unrealised P&L", format: money, pnl: true },
  { key: "mtm_pnl", label: "Day MTM", format: money, pnl: true },
  { key: "charges", label: "Charges", format: money },
  { key: "net_mtm", label: "Net MTM (after charges)", format: money, pnl: true },
  { key: "open_positions", label: "Open positions", format: quantity },
];

const STATUS = {
  DIFFERENT: { label: "Different", tone: "short" },
  [`ONLY_${FIRST}`]: { label: `Only ${brokerLabel(FIRST)}`, tone: "warn" },
  [`ONLY_${SECOND}`]: { label: `Only ${brokerLabel(SECOND)}`, tone: "warn" },
  MATCH: { label: "Match", tone: "long" },
};

function initialParams() {
  const params = readHashParams();
  const exchange = String(params.exchange || "").toUpperCase();
  return {
    exchange: EXCHANGES.some((e) => e.value === exchange) ? exchange : "NSE",
    date: DATE_RE.test(params.date || "") ? params.date : "",
  };
}

function diff(a, b) {
  const value = Number(b || 0) - Number(a || 0);
  return Math.abs(value) > 0.005 ? value : 0;
}

function signed(format, value) {
  return `${value > 0 ? "+" : ""}${format(value)}`;
}

// One date per button: indigo dot = Motilal net position, amber dot = HKKR; amber background = only one broker.
function CompareDateStrip({ year, month, viewDate, days, mismatches, onPick }) {
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  return (
    <div className="grid grid-cols-8 gap-1.5 sm:grid-cols-16" role="group" aria-label="Choose date">
      {Array.from({ length: daysInMonth }, (_, index) => index + 1).map((day) => {
        const value = dateString(year, month, day);
        const selected = viewDate === value;
        const brokers = days.get(value) || [];
        const both = brokers.length === BROKERS.length;
        const checked = both && mismatches !== null; // null: the match check has not answered yet
        const differs = checked ? mismatches[value] : null;
        const title = brokers.length === 0 ? "No net position at either broker"
          : [...BROKERS.map((b) => `${b.label}: ${brokers.includes(b.value) ? "net position uploaded" : "missing"}`),
            ...(differs ? [`Not matched: ${differs.join(", ")}`] : checked ? ["Every value matches"] : both ? ["Checking the values…"] : [])].join("\n");
        return (
          <button key={value} type="button" onClick={() => onPick(value)} aria-pressed={selected} title={title}
            className={cn(
              "relative h-8 cursor-pointer rounded-md border text-xs tabular-nums transition-colors",
              selected ? cn("border-primary bg-primary font-semibold text-primary-foreground shadow-sm", differs && "ring-2 ring-red-500 ring-offset-1")
                : differs ? "border-red-600 bg-red-500 font-semibold text-white hover:bg-red-600 dark:border-red-700 dark:bg-red-700 dark:hover:bg-red-600"
                : both && !checked ? "border-border bg-muted font-semibold text-foreground hover:bg-accent"
                : both ? "border-emerald-200 bg-emerald-50 font-semibold text-emerald-800 hover:bg-emerald-100 dark:border-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-300 dark:hover:bg-emerald-950"
                  : brokers.length ? "border-amber-200 bg-amber-50 font-semibold text-amber-800 hover:bg-amber-100 dark:border-amber-900 dark:bg-amber-950/50 dark:text-amber-300 dark:hover:bg-amber-950"
                    : "bg-card text-muted-foreground hover:bg-accent hover:text-accent-foreground",
            )}>
            {day} {MONTH_NAMES[month].slice(0, 3)}
            {brokers.length > 0 && (
              <span className="absolute top-0.5 right-0.5 flex" aria-hidden="true">
                {brokers.map((b) => <span key={b} className="p-0.5"><span className={cn("block size-1.5 rounded-full", BROKER_DOT[b])} /></span>)}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {BROKERS.map((b) => (
        <span key={b.value} className="flex items-center gap-1.5"><span className={cn("size-1.5 rounded-full", BROKER_DOT[b.value])} />{b.label} net position</span>
      ))}
      <span className="flex items-center gap-1.5"><span className="size-2.5 rounded-sm border border-emerald-200 bg-emerald-50 dark:border-emerald-900 dark:bg-emerald-950/50" />Every value matches</span>
      <span className="flex items-center gap-1.5"><span className="size-2.5 rounded-sm border border-red-600 bg-red-500" />A value doesn't match</span>
      <span className="flex items-center gap-1.5"><span className="size-2.5 rounded-sm border border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/50" />Only one broker uploaded</span>
    </div>
  );
}

function PnlCard({ data, loading, error }) {
  return (
    <div className={cn("overflow-hidden rounded-xl border bg-card shadow-card transition-opacity", loading && "opacity-55")}>
      <div className="border-b px-3 py-2 text-xs font-semibold">Day P&amp;L (Backoffice engine)</div>
      <ErrorMessage>{error}</ErrorMessage>
      {data && (
        <table className="w-full text-xs">
          <thead className="bg-muted text-[11px] uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-3 py-1.5 text-left font-semibold">Figure</th>
              {BROKERS.map((b) => <th key={b.value} className="px-3 py-1.5 text-right font-semibold">{b.label}</th>)}
              <th className="px-3 py-1.5 text-right font-semibold">{brokerLabel(SECOND)} − {brokerLabel(FIRST)}</th>
            </tr>
          </thead>
          <tbody>
            {PNL_ROWS.map((row) => {
              const a = data.values[FIRST]?.row?.[row.key];
              const b = data.values[SECOND]?.row?.[row.key];
              const both = a !== undefined && a !== null && b !== undefined && b !== null;
              const d = both ? diff(a, b) : 0;
              return (
                <tr key={row.key} className={cn("border-t", d !== 0 && "bg-amber-50 dark:bg-amber-950/40")}>
                  <td className="px-3 py-1.5 font-medium">{row.label}</td>
                  {[a, b].map((value, i) => (
                    <td key={i} className={cn("px-3 py-1.5 text-right tabular-nums", row.pnl && pnlClass(value))}>{value === undefined || value === null ? "—" : row.format(value)}</td>
                  ))}
                  <td className={cn("px-3 py-1.5 text-right font-semibold tabular-nums", d !== 0 ? "text-loss" : "text-muted-foreground")}>
                    {!both ? "—" : d === 0 ? "Match" : signed(row.format, d)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {data && BROKERS.map((b) => {
        const v = data.values[b.value];
        if (v?.error) return <p key={b.value} className="border-t px-3 py-1.5 text-xs text-loss">{b.label}: {v.error}</p>;
        if (v && !v.row) return <p key={b.value} className="border-t px-3 py-1.5 text-xs text-muted-foreground">{b.label}: no P&amp;L for this day.</p>;
        return null;
      })}
    </div>
  );
}

function TotalsCard({ data, loading }) {
  // MTM left out: each broker calculates its MTM column differently (the Day P&L card compares the engine's MTM).
  const rows = [{ key: "contracts", label: "Contracts", format: quantity }, ...FIELDS.filter((f) => !["close_rate", "mtm"].includes(f.key))];
  return (
    <div className={cn("overflow-hidden rounded-xl border bg-card shadow-card transition-opacity", loading && "opacity-55")}>
      <div className="border-b px-3 py-2 text-xs font-semibold">Net position totals</div>
      <table className="w-full text-xs">
        <thead className="bg-muted text-[11px] uppercase tracking-wide text-muted-foreground">
          <tr>
            <th className="px-3 py-1.5 text-left font-semibold">Total</th>
            {BROKERS.map((b) => <th key={b.value} className="px-3 py-1.5 text-right font-semibold">{b.label}</th>)}
            <th className="px-3 py-1.5 text-right font-semibold">{brokerLabel(SECOND)} − {brokerLabel(FIRST)}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const a = data.totals[FIRST]?.[row.key];
            const b = data.totals[SECOND]?.[row.key];
            const d = diff(a, b);
            return (
              <tr key={row.key} className={cn("border-t", d !== 0 && "bg-amber-50 dark:bg-amber-950/40")}>
                <td className="px-3 py-1.5 font-medium">{row.label}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{row.format(a)}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{row.format(b)}</td>
                <td className={cn("px-3 py-1.5 text-right font-semibold tabular-nums", d !== 0 ? "text-loss" : "text-muted-foreground")}>{d === 0 ? "Match" : signed(row.format, d)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function OptionBadge({ type }) {
  if (type === "FX") return <ToneBadge>FUT</ToneBadge>;
  return <ToneBadge tone={type === "CE" ? "call" : "put"}>{type}</ToneBadge>;
}

// Motilal value over HKKR value; a differing cell is highlighted and shows HKKR − Motilal.
function PairCell({ row, field }) {
  const a = row.values[FIRST]?.[field.key];
  const b = row.values[SECOND]?.[field.key];
  const d = row.differences?.[field.key];
  return (
    <TableCell className={cn(cellClass({ num: true }), d !== undefined && "bg-amber-50 dark:bg-amber-950/40")}>
      <div className={cn(!row.values[FIRST] && "text-muted-foreground/50")}>{row.values[FIRST] ? field.format(a) : "—"}</div>
      <div className={cn("text-muted-foreground", !row.values[SECOND] && "text-muted-foreground/50")}>{row.values[SECOND] ? field.format(b) : "—"}</div>
      {d !== undefined && <div className="font-semibold text-loss">Δ {signed(field.format, d)}</div>}
    </TableCell>
  );
}

export default function ComparePage() {
  const [initial] = useState(initialParams);
  const [exchange, setExchange] = useState(initial.exchange);
  const [viewDate, setViewDate] = useState(initial.date);
  const [allDays, setAllDays] = useState([]);
  const [positions, setPositions] = useState(null);
  const [pnl, setPnl] = useState(null);
  const [loading, setLoading] = useState(false);
  const [pnlLoading, setPnlLoading] = useState(false);
  const [error, setError] = useState("");
  const [pnlError, setPnlError] = useState("");
  const [status, setStatus] = useState("ALL");
  const [searchText, setSearchText] = useState("");
  const [mismatches, setMismatches] = useState(null);
  const [daysError, setDaysError] = useState("");

  const shownDate = viewDate || today();
  const selected = new Date(`${shownDate}T00:00:00`);
  const selectedYear = selected.getFullYear();
  const selectedMonth = selected.getMonth();
  const years = Array.from({ length: 9 }, (_, i) => selectedYear - 5 + i);
  const days = useMemo(() => new Map(allDays.filter((d) => d.exchange === exchange).map((d) => [d.date, d.brokers])), [allDays, exchange]);

  useEffect(() => { writeHashParams(VIEWS.COMPARE, { exchange, date: viewDate }); }, [exchange, viewDate]);

  useEffect(() => {
    requestJson("/api/compare/days")
      .then((rows) => {
        setAllDays(rows || []);
        const newest = (rows || []).reduce((latest, d) => (d.date > latest ? d.date : latest), "");
        setViewDate((current) => current || newest || today());
      })
      .catch((err) => setDaysError(err.message));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setMismatches(null);
    requestJson(`/api/compare/mismatches?exchange=${exchange}`, { signal: controller.signal })
      .then((data) => { setMismatches(data || {}); setDaysError(""); })
      .catch((err) => { if (err.name !== "AbortError") setDaysError(`The match check of the dates failed: ${err.message}`); });
    return () => controller.abort();
  }, [exchange]);

  useEffect(() => {
    if (!viewDate) return undefined;
    const controller = new AbortController();
    const params = new URLSearchParams({ exchange, trade_date: viewDate });
    setLoading(true); setError("");
    requestJson(`/api/compare/net-positions?${params}`, { signal: controller.signal })
      .then(setPositions)
      .catch((err) => { if (err.name !== "AbortError") { setPositions(null); setError(err.message); } })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    setPnlLoading(true); setPnlError("");
    requestJson(`/api/compare/pnl?${params}`, { signal: controller.signal })
      .then(setPnl)
      .catch((err) => { if (err.name !== "AbortError") { setPnl(null); setPnlError(err.message); } })
      .finally(() => { if (!controller.signal.aborted) setPnlLoading(false); });
    return () => controller.abort();
  }, [exchange, viewDate]);

  function changeMonth(monthIndex) {
    const day = Math.min(selected.getDate(), new Date(selectedYear, Number(monthIndex) + 1, 0).getDate());
    setViewDate(dateString(selectedYear, Number(monthIndex), day));
  }
  function changeYear(year) {
    const day = Math.min(selected.getDate(), new Date(Number(year), selectedMonth + 1, 0).getDate());
    setViewDate(dateString(Number(year), selectedMonth, day));
  }

  const counts = positions?.counts || {};
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
  const statusOptions = [
    { value: "ALL", label: `All ${total}` },
    ...Object.entries(STATUS).map(([value, s]) => ({ value, label: `${s.label} ${counts[value] || 0}` })),
  ];
  // The table is hundreds of rows of paired cells: built only when its rows, filter or search change (not on
  // every loading flag), and the search is deferred so typing stays responsive.
  const search = useDeferredValue(searchText).trim().toLowerCase();
  const rows = useMemo(() => (positions?.rows || []).filter((row) => (status === "ALL" || row.status === status)
    && (!search || [row.symbol, row.underlying, row.expiry, row.option_type, String(row.strike)].some((v) => String(v || "").toLowerCase().includes(search)))),
  [positions, status, search]);
  const tableRows = useMemo(() => rows.map((row) => (
    <TableRow key={`${row.exchange}|${row.symbol}|${row.expiry}|${row.strike}|${row.option_type}`}>
      <TableCell className={cellClass()}><span className="font-semibold">{row.underlying}</span> <span className="text-muted-foreground">{row.symbol}</span></TableCell>
      <TableCell className={cellClass()}>{row.expiry}</TableCell>
      <TableCell className={cellClass({ num: true })}>{row.option_type === "FX" ? "—" : quantity(row.strike)}</TableCell>
      <TableCell className={cellClass()}><OptionBadge type={row.option_type} /></TableCell>
      <TableCell className={cellClass()}><ToneBadge tone={STATUS[row.status]?.tone}>{STATUS[row.status]?.label || row.status}</ToneBadge></TableCell>
      {FIELDS.map((f) => <PairCell key={f.key} row={row} field={f} />)}
    </TableRow>
  )), [rows]);

  const header = [
    <TableHead key="contract" className={headClass()}>Contract</TableHead>,
    <TableHead key="expiry" className={headClass()}>Expiry</TableHead>,
    <TableHead key="strike" className={headClass(true)}>Strike</TableHead>,
    <TableHead key="opt" className={headClass()}>Opt</TableHead>,
    <TableHead key="status" className={headClass()}>Status</TableHead>,
    ...FIELDS.map((f) => <TableHead key={f.key} className={headClass(true)}>{f.label}</TableHead>),
  ];

  return (
    <>
      <section className="flex shrink-0 flex-col gap-3 rounded-xl border bg-card p-3 shadow-card" aria-label="Comparison controls">
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl label="Exchange" options={EXCHANGES} value={exchange} onChange={setExchange} />
          <div className="relative min-w-[180px] flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
            <Input type="search" aria-label="Search contracts" placeholder="Search symbol, strike, CE/PE…" className="h-8 pl-8 text-sm"
              value={searchText} onChange={(event) => setSearchText(event.target.value)} />
          </div>
          <div className="ml-auto flex items-center gap-2">
            <Select value={String(selectedMonth)} onValueChange={changeMonth}>
              <SelectTrigger size="sm" className="w-[120px]" aria-label="Month"><SelectValue /></SelectTrigger>
              <SelectContent>{MONTH_NAMES.map((month, index) => <SelectItem key={month} value={String(index)}>{month}</SelectItem>)}</SelectContent>
            </Select>
            <Select value={String(selectedYear)} onValueChange={changeYear}>
              <SelectTrigger size="sm" className="w-[88px]" aria-label="Year"><SelectValue /></SelectTrigger>
              <SelectContent>{years.map((year) => <SelectItem key={year} value={String(year)}>{year}</SelectItem>)}</SelectContent>
            </Select>
          </div>
        </div>
        <CompareDateStrip year={selectedYear} month={selectedMonth} viewDate={viewDate} days={days} mismatches={mismatches} onPick={setViewDate} />
        <Legend />
      </section>

      <ErrorMessage>{error || daysError}</ErrorMessage>
      {positions && total > 0 && (
        <div className="grid shrink-0 gap-3 lg:grid-cols-2">
          <TotalsCard data={positions} loading={loading} />
          <PnlCard data={pnl} loading={pnlLoading} error={pnlError} />
        </div>
      )}

      <section className="flex min-h-[320px] flex-col gap-3 sm:min-h-0 sm:flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl label="Show" options={statusOptions} value={status} onChange={setStatus} />
          <span className="text-xs text-muted-foreground">Each cell: {brokerLabel(FIRST)} on top, {brokerLabel(SECOND)} below; Δ = {brokerLabel(SECOND)} − {brokerLabel(FIRST)}. MTM is each broker's own column (calculated differently), so it doesn't affect Match.</span>
        </div>
        {rows.length > 0 ? (
          <DataTable header={header} loading={loading}>
            {tableRows}
          </DataTable>
        ) : loading ? (
          <TableSkeleton header={header} columns={header.length} />
        ) : (
          <EmptyState title={total ? "No contracts match the filter" : `No ${exchange} net position at either broker for ${formatDate(viewDate) || "this day"}`}>
            {total ? "Change the status filter or the search." : "Upload the day's net position for Motilal and for HKKR (switch the broker in the top bar)."}
          </EmptyState>
        )}
      </section>
    </>
  );
}
