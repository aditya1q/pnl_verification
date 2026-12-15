import { cellClass, totalClass } from "@/components/common/DataTable";
import { TableCell } from "@/components/ui/table";
import { money, pnlClass } from "@/utils/format";
import { CHARGE_COLUMNS } from "./columns";

// MCX charge cells of a day / month row (or the totals row): each charge, the total, and Net MTM.
export default function ChargeCells({ row, total = false }) {
  const style = total ? totalClass : cellClass;
  return CHARGE_COLUMNS.map(({ label, field }) => {
    const value = field === "net_mtm" || field === "charges" ? row[field] : row.charge_detail?.[field];
    const strong = field === "net_mtm" || field === "charges";
    return (
      <TableCell key={label} className={style({ num: true, strong, tone: field === "net_mtm" ? pnlClass(value) : undefined })}>
        {money(value)}
      </TableCell>
    );
  });
}
