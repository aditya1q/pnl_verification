import { BarChart3, GitCompare, LayoutList } from "lucide-react";
import SegmentedControl from "@/components/common/SegmentedControl";
import { Button } from "@/components/ui/button";
import { BROKERS, useBroker } from "@/hooks/useBroker";
import { VIEWS } from "@/hooks/useHashView";
import { cn } from "@/lib/utils";
import UserMenu from "./UserMenu";

const PAGES = [
  { view: VIEWS.NET_POSITION, href: "#netposition", label: "Net Position", icon: LayoutList },
  { view: VIEWS.BACKOFFICE, href: "#backoffice", label: "Backoffice P&L", icon: BarChart3 },
  { view: VIEWS.COMPARE, href: "#compare", label: "Compare", icon: GitCompare },
];

export default function TopBar({ view }) {
  const [broker, setBroker] = useBroker();
  const compare = view === VIEWS.COMPARE; // reads both brokers
  return (
    <header className="shrink-0 border-b bg-card">
      <div className="mx-auto flex h-14 w-full max-w-[98%] items-center gap-3 px-4">
        <div className="grid size-8 place-items-center rounded-lg bg-primary font-display text-xs font-extrabold text-primary-foreground">TD</div>
        <div className="leading-tight">
          <div className="font-display text-sm font-extrabold">Trader Data</div>
          <div className="hidden text-[11px] text-muted-foreground sm:block">NSE / BSE F&amp;O · MCX back office</div>
        </div>
        <nav className="flex items-center gap-1 sm:ml-6" aria-label="Pages">
          {PAGES.map(({ view: target, href, label, icon: Icon }) => {
            const active = view === target;
            return (
              <Button key={target} asChild variant={active ? "secondary" : "ghost"} size="sm"
                className={cn("text-xs font-semibold", !active && "text-muted-foreground")}>
                <a href={href} aria-current={active ? "page" : undefined}><Icon /> {label}</a>
              </Button>
            );
          })}
        </nav>
        <div className="ml-auto flex items-center gap-2">
          {compare ? (
            <span className="text-xs font-semibold text-muted-foreground">Motilal vs HKKR</span>
          ) : (
            <>
              <span className="hidden text-xs font-medium text-muted-foreground md:inline">Broker</span>
              <SegmentedControl label="Broker" options={BROKERS} value={broker} onChange={setBroker} />
            </>
          )}
        </div>
        <div className="border-l pl-3"><UserMenu /></div>
      </div>
    </header>
  );
}
