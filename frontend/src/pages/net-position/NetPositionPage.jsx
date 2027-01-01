import { useEffect, useMemo, useState } from "react";
import { Search, Upload } from "lucide-react";
import { requestJson } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import SegmentedControl from "@/components/common/SegmentedControl";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useBroker } from "@/hooks/useBroker";
import { readHashParams, VIEWS, writeHashParams } from "@/hooks/useHashView";
import { cn } from "@/lib/utils";
import { McxBhavcopyModal, McxTradeFileModal, McxUploadModal, McxUploadResultModal } from "@/pages/mcx/McxUploadModal";
import { dateString, MONTH_NAMES, today } from "@/utils/dates";
import CfUploadModal from "./CfUploadModal";
import { PAGE_SIZE } from "./columns";
import NetPositionTable from "./NetPositionTable";
import UploadModal from "./UploadModal";
import UploadResultModal from "./UploadResultModal";

const EXCHANGES = [{ value: "NSE", label: "NSE" }, { value: "BSE", label: "BSE" }, { value: "MCX", label: "MCX" }];
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

// Initial exchange / date from the URL (#netposition?exchange=BSE&date=2026-11-12); invalid values are ignored.
function initialParams() {
  const params = readHashParams();
  const exchange = String(params.exchange || "").toUpperCase();
  return {
    exchange: EXCHANGES.some((e) => e.value === exchange) ? exchange : "NSE",
    date: DATE_RE.test(params.date || "") ? params.date : "",
  };
}

// MCX per-day uploads besides the net position: one dot each, blinking while the file is missing.
const UPLOAD_DOTS = [
  { key: "bhavcopy", label: "MCX bhavcopy", color: "bg-sky-500", needed: () => true },
  { key: "expiryFile", label: "Expiry trade file", color: "bg-violet-500", needed: (s) => s.expiryDay },
];

function uploadNotes(status) {
  return UPLOAD_DOTS.filter((dot) => dot.needed(status))
    .map((dot) => (status[dot.key] ? `${dot.label} uploaded` : `${dot.label} missing: upload it for this day`));
}

function UploadDot({ dot, status }) {
  if (!status || !dot.needed(status)) return null;
  const uploaded = status[dot.key];
  return (
    <span className="p-0.5" title={uploaded ? `${dot.label} uploaded` : `${dot.label} missing: upload it for this day`}>
      <span className={cn("block size-1.5 rounded-full", dot.color, !uploaded && "animate-blink ring-2 ring-red-500")} />
    </span>
  );
}

export function UploadDotsLegend() {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      <span className="flex items-center gap-1.5"><span className="size-1.5 rounded-full bg-emerald-500" />Net position</span>
      {UPLOAD_DOTS.map((dot) => (
        <span key={dot.key} className="flex items-center gap-1.5"><span className={cn("size-1.5 rounded-full", dot.color)} />{dot.label}{dot.key === "expiryFile" && " (option expiry days)"}</span>
      ))}
      <span className="flex items-center gap-1.5"><span className="size-1.5 animate-blink rounded-full bg-muted-foreground ring-2 ring-red-500" />Blinking: file missing</span>
    </div>
  );
}

export function DateStrip({ year, month, viewDate, loadedDays, onPick, uploadStatus }) {
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  return (
    <div className="grid grid-cols-8 gap-1.5 sm:grid-cols-16" role="group" aria-label="Choose date">
      {Array.from({ length: daysInMonth }, (_, index) => index + 1).map((day) => {
        const value = dateString(year, month, day);
        const selected = viewDate === value;
        const hasData = loadedDays.has(value);
        const status = uploadStatus?.get(value);
        const notes = status ? uploadNotes(status) : [];
        return (
          <button key={value} type="button" onClick={() => onPick(value)} aria-pressed={selected}
            title={[hasData ? "Net position imported" : "No net position for this day", ...notes].join("\n")}
            className={cn(
              "relative h-8 cursor-pointer rounded-md border text-xs tabular-nums transition-colors",
              selected ? "border-primary bg-primary font-semibold text-primary-foreground shadow-sm"
                : hasData ? "border-emerald-200 bg-emerald-50 font-semibold text-emerald-800 hover:bg-emerald-100 dark:border-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-300 dark:hover:bg-emerald-950"
                  : "bg-card text-muted-foreground hover:bg-accent hover:text-accent-foreground",
            )}>
            {day} {MONTH_NAMES[month].slice(0, 3)}
            {/* top-right: net position (green), bhavcopy (blue), expiry trade file (violet, expiry days) */}
            <span className="absolute top-0.5 right-0.5 flex" aria-hidden="true">
              {hasData && !selected && <span className="p-0.5"><span className="block size-1.5 rounded-full bg-emerald-500" /></span>}
              <UploadDot dot={UPLOAD_DOTS[0]} status={status} />
              <UploadDot dot={UPLOAD_DOTS[1]} status={status} />
            </span>
          </button>
        );
      })}
    </div>
  );
}

export default function NetPositionPage() {
  const { canWrite } = useAuth();
  const [initial] = useState(initialParams);
  const [exchange, setExchange] = useState(initial.exchange);
  const [viewDate, setViewDate] = useState(initial.date);
  const [days, setDays] = useState([]);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadResult, setUploadResult] = useState(null);
  const [mcxResult, setMcxResult] = useState(null);
  const [bhavOpen, setBhavOpen] = useState(false);
  const [tradeOpen, setTradeOpen] = useState(false);
  const [cfOpen, setCfOpen] = useState(false);
  const [broker] = useBroker();
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState(null);
  const [dataError, setDataError] = useState("");
  const [daysError, setDaysError] = useState("");
  const [page, setPage] = useState(0);
  const [sort, setSort] = useState({ key: "line", dir: "asc" });
  const [searchText, setSearchText] = useState("");
  const [daysKey, setDaysKey] = useState(0);

  const shownDate = viewDate || today();
  const selected = new Date(`${shownDate}T00:00:00`);
  const selectedYear = selected.getFullYear();
  const selectedMonth = selected.getMonth();
  const years = Array.from({ length: 9 }, (_, i) => selectedYear - 5 + i);
  const loadedDays = useMemo(() => new Set(days.filter((d) => d.exchange === exchange).map((d) => d.date)), [days, exchange]);
  // MCX: per day, whether the bhavcopy and (on option expiry days) the exchange trade file are uploaded.
  const uploadStatus = useMemo(() => new Map(days.filter((d) => d.exchange === "MCX").map((d) => [d.date, {
    bhavcopy: Boolean(d.bhavcopy), expiryDay: Boolean(d.expiry_day), expiryFile: Boolean(d.expiry_file),
  }])), [days]);

  // Keep the URL in step with the selected exchange and date.
  useEffect(() => {
    writeHashParams(VIEWS.NET_POSITION, { exchange, date: viewDate });
  }, [exchange, viewDate]);

  const mcx = exchange === "MCX"; // MCX has its own report, upload and collection

  // Imported days (NSE / BSE and MCX); open on the newest one (unless the URL named a date).
  useEffect(() => {
    let current = true; // a newer load of the days list wins
    Promise.all([requestJson("/api/net-positions/days"), requestJson("/api/mcx/net-positions/days")])
      .then(([rows, mcxRows]) => {
        if (!current) return;
        setDaysError("");
        const all = [...(rows || []), ...(mcxRows || [])];
        setDays(all);
        const newest = all.reduce((latest, d) => (d.date > latest ? d.date : latest), "");
        setViewDate((current) => current || newest || today());
      })
      .catch((err) => { if (current) setDaysError(err.message); });
    return () => { current = false; };
  }, [daysKey]);

  useEffect(() => {
    if (!viewDate) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setLoading(true); setDataError("");
      try {
        const params = new URLSearchParams({
          ...(mcx ? {} : { exchange }), trade_date: viewDate, sort: sort.key, order: sort.dir,
          limit: String(PAGE_SIZE), skip: String(page * PAGE_SIZE),
        });
        if (searchText.trim()) params.set("search", searchText.trim());
        setData(await requestJson(`${mcx ? "/api/mcx/net-positions" : "/api/net-positions"}?${params}`, { signal: controller.signal }));
      } catch (err) {
        if (err.name !== "AbortError") { setData(null); setDataError(err.message); }
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }, 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [exchange, mcx, viewDate, page, sort.key, sort.dir, searchText, daysKey]);

  function changeViewDate(value) { setViewDate(value); setPage(0); }
  function changeMonth(monthIndex) {
    const day = Math.min(selected.getDate(), new Date(selectedYear, Number(monthIndex) + 1, 0).getDate());
    changeViewDate(dateString(selectedYear, Number(monthIndex), day));
  }
  function changeYear(year) {
    const day = Math.min(selected.getDate(), new Date(Number(year), selectedMonth + 1, 0).getDate());
    changeViewDate(dateString(Number(year), selectedMonth, day));
  }
  function changeSort(key) {
    setSort((prev) => ({ key, dir: prev.key === key && prev.dir === "asc" ? "desc" : "asc" }));
    setPage(0);
  }
  function handleImported(result) {
    if (mcx) setMcxResult(result); else setUploadResult(result);
    setUploadOpen(false);
    setViewDate(result.date); setPage(0); setDaysKey((v) => v + 1);
  }

  return (
    <>
      <section className="flex shrink-0 flex-col gap-3 rounded-xl border bg-card p-3 shadow-card" aria-label="Net position controls">
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl label="Exchange" options={EXCHANGES} value={exchange}
            onChange={(value) => { setExchange(value); setPage(0); }} />
          <div className="relative min-w-[180px] flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
            <Input type="search" aria-label="Search contracts" placeholder="Search symbol, strike, CE/PE…" className="h-8 pl-8 text-sm"
              value={searchText} onChange={(event) => { setSearchText(event.target.value); setPage(0); }} />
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
            {canWrite && broker === "HKKR" && <Button size="sm" variant="outline" onClick={() => setCfOpen(true)}><Upload /> Upload C/F</Button>}
            {canWrite && mcx && <Button size="sm" variant="outline" onClick={() => setTradeOpen(true)}><Upload /> Upload expiry trade file</Button>}
            {canWrite && mcx && <Button size="sm" variant="outline" onClick={() => setBhavOpen(true)}><Upload /> Upload MCX bhavcopy</Button>}
            {canWrite && <Button size="sm" onClick={() => setUploadOpen(true)}><Upload /> {mcx ? "Upload MCX net position" : "Upload net position"}</Button>}
          </div>
        </div>
        <DateStrip year={selectedYear} month={selectedMonth} viewDate={viewDate} loadedDays={loadedDays} onPick={changeViewDate}
          uploadStatus={mcx ? uploadStatus : undefined} />
        {mcx && <UploadDotsLegend />}
      </section>

      <NetPositionTable exchange={exchange} viewDate={viewDate} data={data} loading={loading} error={dataError || daysError}
        searching={Boolean(searchText.trim())} sort={sort} onSort={changeSort} page={page} onPage={setPage} />

      <UploadModal open={uploadOpen && !mcx} onClose={() => setUploadOpen(false)} onImported={handleImported} />
      <McxUploadModal open={uploadOpen && mcx} onClose={() => setUploadOpen(false)} onImported={handleImported} />
      <UploadResultModal result={uploadResult} onClose={() => setUploadResult(null)} />
      <McxUploadResultModal result={mcxResult} onClose={() => setMcxResult(null)} />
      <McxBhavcopyModal open={bhavOpen && mcx} onClose={() => setBhavOpen(false)} onImported={() => setDaysKey((v) => v + 1)} />
      <CfUploadModal open={cfOpen && broker === "HKKR"} mcx={mcx} onClose={() => setCfOpen(false)} onImported={() => setDaysKey((v) => v + 1)} />
      <McxTradeFileModal open={tradeOpen && mcx} onClose={() => setTradeOpen(false)} onImported={() => setDaysKey((v) => v + 1)} />
    </>
  );
}
