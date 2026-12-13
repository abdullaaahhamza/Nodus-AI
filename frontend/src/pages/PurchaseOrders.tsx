import { useState, type FormEvent } from "react";
import { useNavigate, useParams } from "react-router-dom";
import MedicinePicker, { type MedicineLite } from "../components/MedicinePicker";
import { Badge, Button, Card, ErrorBox, Field, inputCls, Loading, Table, Td } from "../components/ui";
import { api, type Page } from "../lib/api";
import { useAuth } from "../lib/auth";
import { date, dateTime, money, qty } from "../lib/format";
import { useApi, useLocations } from "../lib/hooks";

interface POLine { id: string; medicine_id: string; medicine_name: string | null; quantity: string; quantity_received: string; unit_price: string; gst_rate: string; line_total: string }
interface PO {
  id: string; po_number: string; supplier_id: string; supplier_name: string | null; location_id: string; status: string;
  source: string; expected_delivery_date: string | null; subtotal: string; tax_total: string; grand_total: string;
  notes: string | null; created_at: string; approved_at: string | null; items: POLine[];
}
interface Supplier { id: string; name: string; status?: string }

const tone = (s: string) => (s === "approved" || s === "received" ? "green" : s === "rejected" || s === "cancelled" ? "red" : s === "draft" ? "slate" : "amber");

export default function PurchaseOrders() {
  const { id } = useParams();
  const nav = useNavigate();
  const { can } = useAuth();
  const [status, setStatus] = useState("");
  const list = useApi<Page<PO>>(`/purchase-orders?page_size=50${status ? `&status=${status}` : ""}`);
  const [creating, setCreating] = useState(false);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Purchase Orders</h1>
        <div className="flex gap-2">
          <select className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All statuses</option>
            {["draft", "submitted", "approved", "partially_received", "received", "rejected", "cancelled"].map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}
          </select>
          {can("purchase:create") && <Button onClick={() => setCreating(true)}>New purchase order</Button>}
        </div>
      </div>
      {creating && <CreatePO onClose={() => setCreating(false)} onCreated={(po) => { setCreating(false); void list.reload(); nav(`/purchase-orders/${po.id}`); }} />}
      {id && <PODetail id={id} onChange={() => void list.reload()} />}
      <Card>
        <ErrorBox error={list.error} />
        <Loading show={list.loading && !list.data} />
        {list.data && (
          <Table head={["PO", "Supplier", "Status", "Source", "Total", "Expected", "Created"]} empty={list.data.items.length === 0}>
            {list.data.items.map((p) => (
              <tr key={p.id} className="cursor-pointer hover:bg-slate-50" onClick={() => nav(`/purchase-orders/${p.id}`)}>
                <Td className="font-medium text-brand-700">{p.po_number}</Td>
                <Td>{p.supplier_name}</Td>
                <Td><Badge tone={tone(p.status)}>{p.status.replace("_", " ")}</Badge></Td>
                <Td>{p.source === "agent" ? <Badge tone="blue">agent draft</Badge> : p.source}</Td>
                <Td>{money(p.grand_total)}</Td>
                <Td>{date(p.expected_delivery_date)}</Td>
                <Td>{dateTime(p.created_at)}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  );
}

function PODetail({ id, onChange }: { id: string; onChange: () => void }) {
  const { can } = useAuth();
  const po = useApi<PO>(`/purchase-orders/${id}`);
  const [error, setError] = useState<string | null>(null);
  const [receiving, setReceiving] = useState(false);

  async function act(action: "submit" | "approve" | "reject" | "cancel") {
    setError(null);
    try {
      po.setData(await api<PO>(`/purchase-orders/${id}/${action}`, { method: "POST", body: {} }));
      onChange();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  const p = po.data;
  if (!p) return <Loading show={po.loading} />;
  return (
    <Card
      title={<>{p.po_number} · {p.supplier_name} <Badge tone={tone(p.status)}>{p.status.replace("_", " ")}</Badge></>}
      actions={
        <>
          {p.status === "draft" && can("purchase:create") && <Button variant="secondary" onClick={() => void act("submit")}>Submit for approval</Button>}
          {["draft", "submitted"].includes(p.status) && can("purchase:approve") && (
            <>
              <Button onClick={() => void act("approve")}>Approve</Button>
              <Button variant="danger" onClick={() => void act("reject")}>Reject</Button>
            </>
          )}
          {["approved", "partially_received"].includes(p.status) && can("purchase:receive") && <Button onClick={() => setReceiving(true)}>Receive goods</Button>}
          {!["received", "partially_received", "cancelled"].includes(p.status) && can("purchase:create") && <Button variant="ghost" onClick={() => void act("cancel")}>Cancel</Button>}
        </>
      }
    >
      {p.source === "agent" && <p className="mb-3 rounded-lg bg-brand-50 p-2 text-sm text-brand-700">Drafted by the procurement agent from reorder recommendations. Check quantities and prices before approving.</p>}
      {p.notes && <p className="mb-3 whitespace-pre-line text-sm text-slate-600">{p.notes}</p>}
      <ErrorBox error={error} />
      <Table head={["Medicine", "Ordered", "Received", "Unit price", "GST", "Line total"]}>
        {p.items.map((l) => (
          <tr key={l.id}><Td>{l.medicine_name}</Td><Td>{qty(l.quantity)}</Td><Td>{qty(l.quantity_received)}</Td><Td>{money(l.unit_price)}</Td><Td>{qty(l.gst_rate)}%</Td><Td>{money(l.line_total)}</Td></tr>
        ))}
      </Table>
      <div className="mt-3 text-right text-sm">Subtotal {money(p.subtotal)} · GST {money(p.tax_total)} · <b>Total {money(p.grand_total)}</b></div>
      {receiving && <Receive po={p} onDone={() => { setReceiving(false); void po.reload(); onChange(); }} onCancel={() => setReceiving(false)} />}
    </Card>
  );
}

function Receive({ po, onDone, onCancel }: { po: PO; onDone: () => void; onCancel: () => void }) {
  const open = po.items.filter((l) => Number(l.quantity_received) < Number(l.quantity));
  const [invoice, setInvoice] = useState({ number: "", date: "" });
  const [rows, setRows] = useState(open.map((l) => ({ line: l, quantity: String(Number(l.quantity) - Number(l.quantity_received)), batch_number: "", expiry_date: "", mrp: "" })));
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api("/goods-receipts", {
        body: {
          purchase_order_id: po.id, supplier_id: po.supplier_id, location_id: po.location_id,
          supplier_invoice_number: invoice.number || undefined, supplier_invoice_date: invoice.date || undefined,
          lines: rows.filter((r) => Number(r.quantity) > 0).map((r) => ({
            medicine_id: r.line.medicine_id, purchase_order_item_id: r.line.id, quantity: r.quantity,
            batch: { batch_number: r.batch_number, expiry_date: r.expiry_date, purchase_price: r.line.unit_price, mrp: r.mrp },
          })),
        },
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }
  const upd = (i: number, k: "quantity" | "batch_number" | "expiry_date" | "mrp", v: string) => setRows(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));

  return (
    <form onSubmit={submit} className="mt-4 space-y-3 rounded-lg border border-slate-200 p-3">
      <h3 className="text-sm font-semibold">Goods receipt</h3>
      <div className="grid grid-cols-2 gap-3 md:w-1/2">
        <Field label="Supplier invoice no."><input className={inputCls} value={invoice.number} onChange={(e) => setInvoice({ ...invoice, number: e.target.value })} /></Field>
        <Field label="Invoice date"><input className={inputCls} type="date" value={invoice.date} onChange={(e) => setInvoice({ ...invoice, date: e.target.value })} /></Field>
      </div>
      <Table head={["Medicine", "Qty", "Batch", "Expiry", "MRP"]}>
        {rows.map((r, i) => (
          <tr key={r.line.id}>
            <Td>{r.line.medicine_name}</Td>
            <Td><input className={`${inputCls} w-24`} type="number" min="0" value={r.quantity} onChange={(e) => upd(i, "quantity", e.target.value)} /></Td>
            <Td><input className={inputCls} value={r.batch_number} onChange={(e) => upd(i, "batch_number", e.target.value)} required={Number(r.quantity) > 0} /></Td>
            <Td><input className={inputCls} type="date" value={r.expiry_date} onChange={(e) => upd(i, "expiry_date", e.target.value)} required={Number(r.quantity) > 0} /></Td>
            <Td><input className={`${inputCls} w-28`} type="number" step="0.01" min="0.01" value={r.mrp} onChange={(e) => upd(i, "mrp", e.target.value)} required={Number(r.quantity) > 0} /></Td>
          </tr>
        ))}
      </Table>
      <ErrorBox error={error} />
      <div className="flex gap-2"><Button>Post receipt</Button><Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button></div>
    </form>
  );
}

function CreatePO({ onClose, onCreated }: { onClose: () => void; onCreated: (po: PO) => void }) {
  const suppliers = useApi<Supplier[]>("/suppliers");
  const locations = useLocations();
  const [supplier, setSupplier] = useState("");
  const [location, setLocation] = useState("");
  const [lines, setLines] = useState<{ medicine: MedicineLite; quantity: string; unit_price: string }[]>([]);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      onCreated(await api<PO>("/purchase-orders", {
        body: { supplier_id: supplier, location_id: location, lines: lines.map((l) => ({ medicine_id: l.medicine.id, quantity: l.quantity, unit_price: l.unit_price || undefined })) },
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <Card title="New purchase order (saved as draft)" actions={<Button variant="ghost" onClick={onClose}>Close</Button>}>
      <form onSubmit={submit} className="space-y-3">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Supplier">
            <select className={inputCls} value={supplier} onChange={(e) => setSupplier(e.target.value)} required>
              <option value="">Select…</option>
              {suppliers.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </Field>
          <Field label="Deliver to">
            <select className={inputCls} value={location} onChange={(e) => setLocation(e.target.value)} required>
              <option value="">Select…</option>
              {locations.data?.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
            </select>
          </Field>
          <Field label="Add medicine"><MedicinePicker onPick={(m) => setLines((ls) => (ls.some((l) => l.medicine.id === m.id) ? ls : [...ls, { medicine: m, quantity: "1", unit_price: "" }]))} /></Field>
        </div>
        <Table head={["Medicine", "Quantity", "Unit price (blank = supplier price list)", ""]} empty={lines.length === 0}>
          {lines.map((l, i) => (
            <tr key={l.medicine.id}>
              <Td>{l.medicine.brand_name}</Td>
              <Td><input className={`${inputCls} w-24`} type="number" min="1" value={l.quantity} onChange={(e) => setLines(lines.map((x, j) => (j === i ? { ...x, quantity: e.target.value } : x)))} /></Td>
              <Td><input className={`${inputCls} w-32`} type="number" min="0.01" step="0.01" value={l.unit_price} onChange={(e) => setLines(lines.map((x, j) => (j === i ? { ...x, unit_price: e.target.value } : x)))} /></Td>
              <Td><Button type="button" variant="ghost" onClick={() => setLines(lines.filter((_, j) => j !== i))}>Remove</Button></Td>
            </tr>
          ))}
        </Table>
        <ErrorBox error={error} />
        <Button disabled={lines.length === 0}>Save draft</Button>
      </form>
    </Card>
  );
}
