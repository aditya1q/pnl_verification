import { useEffect, useMemo, useState } from "react";
import { Search, Upload } from "lucide-react";
import { requestJson } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { PAGE_SIZE } from "@/pages/net-position/columns";
import { DateStrip } from "@/pages/net-position/NetPositionPage";
import NetPositionTable from "@/pages/net-position/NetPositionTable";
import { dateString, MONTH_NAMES, today } from "@/utils/dates";
import { McxUploadModal, McxUploadResultModal } from "./McxUploadModal";

// Same screen as the NSE / BSE net position: the day's MCX Clientwise Net Position, as reported (qty in lots).
export default function McxNetPosition({ date, onDate, onImported }) {
  const { canWrite } = useAuth();
  const [viewDate, setViewDate] = useState(date || "");
  const [days, setDays] = useState([]);
  const [daysKey, setDaysKey] = useState(0);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadResult, setUploadResult] = useState(null);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [page, setPage] = useState(0);
  const [sort, setSort] = useState({ key: "line", dir: "asc" });
  const [searchText, setSearchText] = useState("");

  const shownDate = viewDate || today();
  const selected = new Date(`${shownDate}T00:00:00`);
  const selectedYear = selected.getFullYear();
  const selectedMonth = selected.getMonth();
  const years = Array.from({ length: 9 }, (_, i) => selectedYear - 5 + i);
  const loadedDays = useMemo(() => new Set(days.map((d) => d.date)), [days]);

  useEffect(() => { onDate?.(viewDate); }, [viewDate, onDate]);

  // Imported days; open on the newest one (unless a date was given).
  useEffect(() => {
    requestJson("/api/mcx/net-positions/days")
      .then((rows) => {
        setDays(rows || []);
        setViewDate((current) => current || (rows && rows.length ? rows[0].date : today()));
      })
      .catch((err) => setError(err.message));
  }, [daysKey]);

  useEffect(() => {
    if (!viewDate) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setLoading(true); setError("");
      try {
        const params = new URLSearchParams({ trade_date: viewDate, sort: sort.key, order: sort.dir,
          limit: String(PAGE_SIZE), skip: String(page * PAGE_SIZE) });
        if (searchText.trim()) params.set("search", searchText.trim());
        setData(await requestJson(`/api/mcx/net-positions?${params}`, { signal: controller.signal }));
      } catch (err) {
        if (err.name !== "AbortError") { setData(null); setError(err.message); }
      } finally { setLoading(false); }
    }, 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [viewDate, page, sort.key, sort.dir, searchText, daysKey]);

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
    setUploadResult(result); setUploadOpen(false);
    setViewDate(result.date); setPage(0); setDaysKey((v) => v + 1);
    onImported?.();
  }

  const searching = Boolean(searchText.trim());

  return (
    <>
      <section className="flex shrink-0 flex-col gap-3 rounded-xl border bg-card p-3 shadow-card" aria-label="MCX net position controls">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[180px] flex-1 sm:max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
            <Input type="search" aria-label="Search MCX contracts" placeholder="Search commodity, strike, CE/PE…" className="h-8 pl-8 text-sm"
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
            {canWrite && <Button size="sm" onClick={() => setUploadOpen(true)}><Upload /> Upload MCX net position</Button>}
          </div>
        </div>
        <DateStrip year={selectedYear} month={selectedMonth} viewDate={viewDate} loadedDays={loadedDays} onPick={changeViewDate} />
      </section>

      <NetPositionTable exchange="MCX" viewDate={viewDate} data={data} loading={loading} error={error}
        searching={searching} sort={sort} onSort={changeSort} page={page} onPage={setPage} />

      <McxUploadModal open={uploadOpen} onClose={() => setUploadOpen(false)} onImported={handleImported} />
      <McxUploadResultModal result={uploadResult} onClose={() => setUploadResult(null)} />
    </>
  );
}
