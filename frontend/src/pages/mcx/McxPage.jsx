import { useCallback, useEffect, useState } from "react";
import { BarChart3, Layers, LayoutList } from "lucide-react";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { readHashParams, VIEWS, writeHashParams } from "@/hooks/useHashView";
import McxCarryForward from "./McxCarryForward";
import McxNetPosition from "./McxNetPosition";
import McxPnl from "./McxPnl";

// MCX section, kept apart from NSE / BSE: the daily net position, the P&L and the Carry Forward.
const TABS = [
  { value: "netposition", label: "Net Position", icon: LayoutList },
  { value: "pnl", label: "MCX P&L", icon: BarChart3 },
  { value: "cf", label: "C/F positions", icon: Layers },
];
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export default function McxPage() {
  const [initial] = useState(() => {
    const params = readHashParams();
    return { tab: TABS.some((t) => t.value === params.tab) ? params.tab : "netposition",
      date: DATE_RE.test(params.date || "") ? params.date : "" };
  });
  const [tab, setTab] = useState(initial.tab);
  const [date, setDate] = useState(initial.date);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey((v) => v + 1), []);

  // Keep the URL in step (#mcx?tab=netposition&date=2026-11-13).
  useEffect(() => {
    writeHashParams(VIEWS.MCX, { tab, date: tab === "netposition" ? date : "" });
  }, [tab, date]);

  return (
    <Tabs value={tab} onValueChange={setTab} className="flex flex-col gap-3 sm:min-h-0 sm:flex-1 sm:overflow-hidden">
      <div className="flex shrink-0 flex-wrap items-center gap-3">
        <span className="font-display text-sm font-extrabold">MCX</span>
        <TabsList>
          {TABS.map(({ value, label, icon: Icon }) => (
            <TabsTrigger key={value} value={value} className="px-3 text-xs"><Icon /> {label}</TabsTrigger>
          ))}
        </TabsList>
      </div>
      {tab === "netposition" && <McxNetPosition date={date} onDate={setDate} onImported={refresh} />}
      {tab === "pnl" && <McxPnl refreshKey={refreshKey} />}
      {tab === "cf" && <McxCarryForward />}
    </Tabs>
  );
}
