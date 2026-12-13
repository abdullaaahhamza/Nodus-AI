import { useState, type ChangeEvent, type FormEvent } from "react";
import MedicinePicker, { type MedicineLite } from "../components/MedicinePicker";
import { Badge, Button, Card, ErrorBox, Field, inputCls, Loading, Table, Td } from "../components/ui";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { date, money, qty } from "../lib/format";
import { useApi, useLocations } from "../lib/hooks";

interface StockRow {
  location_id: string; medicine_id: string; sku: string; medicine_name: string; generic_name: string;
  on_hand: string; saleable: string; blocked: string; stock_value: string; reorder_level: string;
  nearest_expiry: string | null; batches: number; status: "ok" | "low" | "out";
}
interface Batch {
  id: string; medicine_name: string; batch_number: string; expiry_date: string; days_to_expiry: number;
  quantity_on_hand: string; status: string; mrp: string; saleable: boolean;
}

export default function Inventory() {
  const { can } = useAuth();
  const locations = useLocations();
  const [loc, setLoc] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const params = new URLSearchParams();
  if (loc) params.set("location_id", loc);
  if (q.trim()) params.set("q", q.trim());
  if (status) params.set("status", status);
  const stock = useApi<StockRow[]>(`/inventory?${params}`);
  const expiring = useApi<Batch[]>(`/batches/expiring?days=90${loc ? `&location_id=${loc}` : ""}`);
  const locName = (id: string) => locations.data?.find((l) => l.id === id)?.name ?? "";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <h1 className="text-xl font-semibold">Inventory</h1>
        <div className="flex flex-wrap gap-2">
          <select className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" value={loc} onChange={(e) => setLoc(e.target.value)}>
            <option value="">All locations</option>
            {locations.data?.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
          </select>
          <select className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Any status</option><option value="low">Low</option><option value="out">Out</option><option value="ok">OK</option>
          </select>
          <input className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" placeholder="Filter by name / SKU" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      </div>

      {can("inventory:receive") && <StockIn locations={locations.data ?? []} onDone={() => { void stock.reload(); void expiring.reload(); }} />}

      <Card title="Stock by medicine and location">
        <ErrorBox error={stock.error} />
        <Loading show={stock.loading && !stock.data} />
        {stock.data && (
          <Table head={["Medicine", "Location", "Saleable", "Blocked", "Reorder level", "Nearest expiry", "Value (cost)", "Status"]} empty={stock.data.length === 0}>
            {stock.data.map((r) => (
              <tr key={`${r.location_id}-${r.medicine_id}`}>
                <Td>{r.medicine_name}<div className="text-xs text-slate-500">{r.generic_name} · {r.sku}</div></Td>
                <Td>{locName(r.location_id)}</Td>
                <Td>{qty(r.saleable)}</Td>
                <Td>{qty(r.blocked)}</Td>
                <Td>{qty(r.reorder_level)}</Td>
                <Td>{date(r.nearest_expiry)}</Td>
                <Td>{money(r.stock_value)}</Td>
                <Td><Badge tone={r.status === "out" ? "red" : r.status === "low" ? "amber" : "green"}>{r.status}</Badge></Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>

      <Card title="Batches expiring within 90 days (FEFO: these sell first)">
        <ErrorBox error={expiring.error} />
        {expiring.data && (
          <Table head={["Medicine", "Batch", "Expiry", "Days", "Qty", "MRP", "Status"]} empty={expiring.data.length === 0}>
            {expiring.data.map((b) => (
              <tr key={b.id}>
                <Td>{b.medicine_name}</Td><Td>{b.batch_number}</Td><Td>{date(b.expiry_date)}</Td>
                <Td><Badge tone={b.days_to_expiry <= 30 ? "red" : "amber"}>{b.days_to_expiry}</Badge></Td>
                <Td>{qty(b.quantity_on_hand)}</Td><Td>{money(b.mrp)}</Td>
                <Td>{b.saleable ? <Badge tone="green">saleable</Badge> : <Badge tone="red">{b.status}</Badge>}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  );
}

function StockIn({ locations, onDone }: { locations: { id: string; name: string }[]; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const [med, setMed] = useState<MedicineLite | null>(null);
  const [f, setF] = useState({ location_id: "", batch_number: "", expiry_date: "", quantity: "", purchase_price: "", mrp: "", reference: "" });
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const set = (k: keyof typeof f) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!med) return setError("Pick a medicine");
    setError(null);
    setOk(null);
    try {
      await api("/inventory/stock-in", {
        body: {
          location_id: f.location_id, medicine_id: med.id, quantity: f.quantity, reference: f.reference || undefined,
          movement_type: "opening",
          batch: { batch_number: f.batch_number, expiry_date: f.expiry_date, purchase_price: f.purchase_price, mrp: f.mrp },
        },
      });
      setOk(`Received ${f.quantity} × ${med.brand_name} (${f.batch_number}).`);
      setF({ ...f, batch_number: "", expiry_date: "", quantity: "", purchase_price: "", mrp: "", reference: "" });
      setMed(null);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  if (!open) return <Button variant="secondary" onClick={() => setOpen(true)}>Record opening stock</Button>;
  return (
    <Card title="Record opening stock" actions={<Button variant="ghost" onClick={() => setOpen(false)}>Close</Button>}>
      <p className="mb-3 text-xs text-slate-500">For supplier deliveries use Purchase Orders → Goods receipt, so receipts stay linked to the order.</p>
      <form onSubmit={submit} className="grid gap-3 md:grid-cols-4">
        <div className="md:col-span-2">
          <Field label="Medicine">{med ? <div className="flex items-center gap-2 text-sm"><b>{med.brand_name}</b><Button type="button" variant="ghost" onClick={() => setMed(null)}>change</Button></div> : <MedicinePicker onPick={setMed} />}</Field>
        </div>
        <Field label="Location">
          <select className={inputCls} value={f.location_id} onChange={set("location_id")} required>
            <option value="">Select…</option>
            {locations.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
          </select>
        </Field>
        <Field label="Quantity"><input className={inputCls} type="number" min="1" step="1" value={f.quantity} onChange={set("quantity")} required /></Field>
        <Field label="Batch number"><input className={inputCls} value={f.batch_number} onChange={set("batch_number")} required /></Field>
        <Field label="Expiry date"><input className={inputCls} type="date" value={f.expiry_date} onChange={set("expiry_date")} required /></Field>
        <Field label="Purchase price (₹/unit)"><input className={inputCls} type="number" min="0" step="0.01" value={f.purchase_price} onChange={set("purchase_price")} required /></Field>
        <Field label="MRP (₹/unit, incl. GST)"><input className={inputCls} type="number" min="0.01" step="0.01" value={f.mrp} onChange={set("mrp")} required /></Field>
        <div className="md:col-span-4 flex items-center gap-3">
          <Button>Save</Button>
          <ErrorBox error={error} />
          {ok && <span className="text-sm text-emerald-700">{ok}</span>}
        </div>
      </form>
    </Card>
  );
}
