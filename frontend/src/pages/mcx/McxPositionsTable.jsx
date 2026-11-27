import { useState } from "react";
import { requestJson } from "@/api/client";
import DataTable, { cellClass, TableSkeleton } from "@/components/common/DataTable";
import EmptyState from "@/components/common/EmptyState";
import ErrorMessage from "@/components/common/ErrorMessage";
import ToneBadge from "@/components/common/ToneBadge";
import Pager from "@/components/table/Pager";
import SortHeader, { toggleSort } from "@/components/table/SortHeader";
import { TableCell, TableRow } from "@/components/ui/table";
import { useRemote } from "@/hooks/useRemote";
import { cn } from "@/lib/utils";
import { PAGE_SIZE, POSITION_COLUMNS } from "@/pages/backoffice/columns";
import { filterParams } from "@/pages/backoffice/filters";
import { count, formatDay, money, pnlClass, price } from "@/utils/format";

function source(row) {
  if (row.ltp_source === "BROKER_CLOSE") return `Close ${formatDay(row.ltp_date)}`;
  if (row.ltp_source === "CF_CLOSE") return "C/F close";
  return row.ltp_source || "—";
}

// MCX open positions (qty in price units: lots x lot size), marked to the latest Close Rate. Read-only.
export default function McxPositionsTable({ filters, asOf, refreshKey }) {
  const [sort, setSort] = useState({ key: "unrealized_pnl", dir: "asc" });
  const [page, setPage] = useState(0);
  const params = filterParams(filters, asOf);
  params.set("sort", sort.key); params.set("order", sort.dir);
  params.set("limit", String(PAGE_SIZE)); params.set("skip", String(page * PAGE_SIZE));
  if (asOf) params.set("as_of", asOf);
  const query = params.toString();
  const positions = useRemote((signal) => requestJson(`/api/mcx/backoffice/positions?${query}`, { signal }), [query, refreshKey]);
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
        {s.stale_ltp > 0 && <ToneBadge tone="warn" title="Not traded that day: marked to its last Close Rate">{s.stale_ltp} priced before {formatDay(data.as_of)}</ToneBadge>}
      </div>
      <DataTable header={header} loading={positions.loading}
        footer={<Pager page={page} total={data.total} pageSize={PAGE_SIZE} loading={positions.loading} onPage={setPage} label="open positions" />}>
        {data.rows.map((row) => (
          <TableRow key={`${row.symbol}|${row.expiry}|${row.strike}|${row.option_type}`}>
            <TableCell className={cellClass()}>
              <span className="font-semibold">{row.underlying}</span> <span className="text-muted-foreground">{row.expiry}{row.option_type !== "FX" ? ` ${row.strike} ${row.option_type}` : " FUT"}</span>
              {row.carried_forward && <ToneBadge tone="cf" className="ml-1.5" title="Includes Carry Forward opening position">C/F</ToneBadge>}
            </TableCell>
            <TableCell className={cellClass()}><ToneBadge tone={row.side === "LONG" ? "long" : "short"}>{row.side === "LONG" ? "Long" : "Short"}</ToneBadge></TableCell>
            <TableCell className={cellClass({ num: true })}>{count(row.open_qty)}</TableCell>
            <TableCell className={cellClass({ num: true })}>{price(row.avg_price)}</TableCell>
            <TableCell className={cellClass({ num: true, strong: true })}>{price(row.ltp)}</TableCell>
            <TableCell className={cellClass({ muted: true })}>{source(row)}</TableCell>
            <TableCell className={cellClass({ num: true, strong: true, tone: pnlClass(row.unrealized_pnl) })}>{money(row.unrealized_pnl)}</TableCell>
          </TableRow>
        ))}
      </DataTable>
    </>
  );
}
