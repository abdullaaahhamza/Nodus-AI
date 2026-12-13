import { useState } from "react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge, Card, ErrorBox, Loading, Stat, Table, Td } from "../components/ui";
import { useAuth } from "../lib/auth";
import { date, money, qty } from "../lib/format";
import { useApi, useLocations } from "../lib/hooks";

interface Dashboard {
  period: { start: string; end: string; timezone: string };
  kpis: Record<string, string | number | null>;
  sales_series: { date: string; revenue: string }[];
  top_medicines: { medicine_id: string; name: string; units: string; revenue: string }[];
  low_stock: { medicine_id: string; medicine_name: string; location_id: string; saleable: string; reorder_level: string; status: string }[];
  expiring_soon: { id: string; medicine_name: string; batch_number: string; expiry_date: string; days_to_expiry: number; quantity_on_hand: string }[];
  insights: { severity: string; text: string }[];
}

export default function DashboardPage() {
  const { can } = useAuth();
  const [loc, setLoc] = useState("");
  const locations = useLocations();
  const { data, error, loading } = useApi<Dashboard>(`/dashboard${loc ? `?location_id=${loc}` : ""}`);
  const k = data?.kpis;
  const locName = (id: string) => locations.data?.find((l) => l.id === id)?.name ?? "";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Dashboard</h1>
          {data && <p className="text-sm text-slate-500">{date(data.period.start)} – {date(data.period.end)} · computed from your recorded sales and stock</p>}
        </div>
        <select className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" value={loc} onChange={(e) => setLoc(e.target.value)}>
          <option value="">All locations</option>
          {locations.data?.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
        </select>
      </div>
      <ErrorBox error={error} />
      <Loading show={loading && !data} />
      {k && (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Stat label="Today's sales" value={money(k.today_sales)} hint={`Month to date ${money(k.month_sales)}`} />
            <Stat label="Revenue (30 days)" value={money(k.period_revenue)} hint={`${k.period_invoices} invoices`} />
            <Stat label="Stock value (cost)" value={money(k.stock_value)} hint={k.stock_coverage_days != null ? `${k.stock_coverage_days} days of cover` : undefined} />
            {can("finance:read") && k.period_gross_margin !== undefined ? (
              <Stat label="Gross margin (30 days)" value={money(k.period_gross_margin)} hint="On taxable value, excl. GST" />
            ) : (
              <Stat label="Pending POs" value={String(k.pending_purchase_orders)} />
            )}
            <Stat label="Low / out of stock" value={`${k.low_stock_count} / ${k.out_of_stock_count}`} tone={Number(k.out_of_stock_count) > 0 ? "warn" : "default"} />
            <Stat label={`Expiring ≤ ${k.expiry_window_days} days`} value={String(k.expiring_count)} hint={money(k.expiring_value)} tone={Number(k.expiring_count) > 0 ? "warn" : "default"} />
            <Stat label="Expired on hand" value={String(k.expired_count)} hint={money(k.expired_value)} tone={Number(k.expired_count) > 0 ? "bad" : "default"} />
            <Stat label="High stockout risk" value={String(k.high_stockout_risk_count)} hint={k.stockout_predictions_at ? `Forecast ${date(String(k.stockout_predictions_at))}` : "No forecast run yet"} />
          </div>

          {data.insights.length > 0 && (
            <Card title="Observations (rule-based)">
              <ul className="space-y-2">
                {data.insights.map((i, n) => (
                  <li key={n} className="flex gap-2 text-sm">
                    <Badge tone={i.severity === "critical" ? "red" : i.severity === "warning" ? "amber" : "blue"}>{i.severity}</Badge>
                    {i.text}
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card title="Daily net sales">
            {data.sales_series.length === 0 ? (
              <p className="text-sm text-slate-500">No sales recorded in this period.</p>
            ) : (
              <div className="h-64">
                <ResponsiveContainer>
                  <AreaChart data={data.sales_series.map((p) => ({ date: p.date.slice(5), revenue: Number(p.revenue) }))}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                    <YAxis tick={{ fontSize: 11 }} width={70} tickFormatter={(v: number) => `₹${(v / 1000).toFixed(0)}k`} />
                    <Tooltip formatter={(v) => money(Number(v))} />
                    <Area type="monotone" dataKey="revenue" stroke="#2458c0" fill="#d9eaff" />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </Card>

          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Top medicines">
              <Table head={["Medicine", "Units", "Revenue"]} empty={data.top_medicines.length === 0}>
                {data.top_medicines.map((t) => (
                  <tr key={t.medicine_id}><Td>{t.name}</Td><Td>{qty(t.units)}</Td><Td>{money(t.revenue)}</Td></tr>
                ))}
              </Table>
            </Card>
            <Card title="Low stock">
              <Table head={["Medicine", "Saleable", "Reorder at"]} empty={data.low_stock.length === 0}>
                {data.low_stock.map((s) => (
                  <tr key={`${s.location_id}-${s.medicine_id}`}>
                    <Td>{s.medicine_name}<div className="text-xs text-slate-500">{locName(s.location_id)}</div></Td>
                    <Td><Badge tone={s.status === "out" ? "red" : "amber"}>{qty(s.saleable)}</Badge></Td>
                    <Td>{qty(s.reorder_level)}</Td>
                  </tr>
                ))}
              </Table>
            </Card>
            <Card title="Expiring soon">
              <Table head={["Batch", "Expiry", "Qty"]} empty={data.expiring_soon.length === 0}>
                {data.expiring_soon.map((b) => (
                  <tr key={b.id}>
                    <Td>{b.medicine_name}<div className="text-xs text-slate-500">{b.batch_number}</div></Td>
                    <Td>{date(b.expiry_date)}<div className="text-xs text-slate-500">{b.days_to_expiry} days</div></Td>
                    <Td>{qty(b.quantity_on_hand)}</Td>
                  </tr>
                ))}
              </Table>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
