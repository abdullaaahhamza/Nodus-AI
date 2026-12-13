import { useEffect, useMemo, useState } from "react";
import MedicinePicker, { type MedicineLite } from "../components/MedicinePicker";
import { Badge, Button, Card, ErrorBox, Field, inputCls, Table, Td } from "../components/ui";
import { api } from "../lib/api";
import { date, money, qty } from "../lib/format";
import { useLocations } from "../lib/hooks";

interface CartItem { medicine: MedicineLite; quantity: string; discount_percent: string }
interface QuoteLine {
  medicine_id: string; medicine_name: string; batch_number: string; expiry_date: string; quantity: string;
  mrp: string; gst_rate: string; discount_amount: string; taxable_value: string; tax_amount: string; line_total: string;
  requires_prescription: boolean;
}
interface Quote {
  lines: QuoteLine[]; subtotal: string; discount_total: string; cgst_total: string; sgst_total: string; igst_total: string;
  round_off: string; grand_total: string; prescription_required: boolean;
}
interface Sale { id: string; invoice_number: string; grand_total: string }

const METHODS = ["cash", "upi", "card", "credit", "wallet", "other"] as const;

export default function POS() {
  const locations = useLocations();
  const branches = useMemo(() => (locations.data ?? []).filter((l) => l.kind === "branch"), [locations.data]);
  const [loc, setLoc] = useState("");
  const [cart, setCart] = useState<CartItem[]>([]);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [quoteError, setQuoteError] = useState<string | null>(null);
  const [method, setMethod] = useState<(typeof METHODS)[number]>("cash");
  const [reference, setReference] = useState("");
  const [customer, setCustomer] = useState({ name: "", phone: "" });
  const [rx, setRx] = useState({ prescription_reference: "", doctor_name: "" });
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<Sale | null>(null);
  const [busy, setBusy] = useState(false);
  // One key per checkout attempt: a retried/double-clicked submit cannot create two invoices.
  const [idemKey, setIdemKey] = useState(() => crypto.randomUUID());

  useEffect(() => {
    if (!loc && branches[0]) setLoc(branches[0].id);
  }, [branches, loc]);

  const lines = cart.map((c) => ({ medicine_id: c.medicine.id, quantity: c.quantity || "0", discount_percent: c.discount_percent || "0" }));
  const linesKey = JSON.stringify(lines);
  useEffect(() => {
    setQuote(null);
    setQuoteError(null);
    if (!loc || cart.length === 0 || lines.some((l) => Number(l.quantity) <= 0)) return;
    const t = setTimeout(async () => {
      try {
        setQuote(await api<Quote>("/billing/quote", { body: { location_id: loc, lines } }));
      } catch (e) {
        setQuoteError(e instanceof Error ? e.message : String(e));
      }
    }, 250);
    return () => clearTimeout(t);
  }, [loc, linesKey]);

  function add(m: MedicineLite) {
    setDone(null);
    setCart((c) => (c.some((x) => x.medicine.id === m.id) ? c : [...c, { medicine: m, quantity: "1", discount_percent: "0" }]));
  }

  async function checkout() {
    if (!quote) return;
    setBusy(true);
    setError(null);
    try {
      const sale = await api<Sale>("/sales", {
        headers: { "Idempotency-Key": idemKey },
        body: {
          location_id: loc, lines,
          payments: method === "credit" ? [] : [{ method, amount: quote.grand_total, reference: reference || undefined }],
          customer: customer.name ? { name: customer.name, phone: customer.phone || undefined } : undefined,
          prescription_reference: rx.prescription_reference || undefined,
          doctor_name: rx.doctor_name || undefined,
        },
      });
      setDone(sale);
      setCart([]);
      setCustomer({ name: "", phone: "" });
      setRx({ prescription_reference: "", doctor_name: "" });
      setReference("");
      setIdemKey(crypto.randomUUID());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function openInvoice(id: string) {
    const blob = await api<Blob>(`/sales/${id}/invoice.pdf`);
    window.open(URL.createObjectURL(blob), "_blank", "noopener");
  }

  return (
    <div className="grid gap-6 xl:grid-cols-3">
      <div className="space-y-4 xl:col-span-2">
        <div className="flex items-center justify-between gap-3">
          <h1 className="text-xl font-semibold">Point of Sale</h1>
          <select className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm" value={loc} onChange={(e) => setLoc(e.target.value)}>
            {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
          </select>
        </div>
        <MedicinePicker onPick={add} />
        <Card title="Cart">
          <Table head={["Medicine", "Qty", "Disc %", "Batch (FEFO)", "GST", "Amount", ""]} empty={cart.length === 0}>
            {cart.map((c, i) => {
              const ql = quote?.lines.filter((l) => l.medicine_id === c.medicine.id) ?? [];
              return (
                <tr key={c.medicine.id}>
                  <Td>{c.medicine.brand_name}{ql.some((l) => l.requires_prescription) && <> <Badge tone="amber">Rx</Badge></>}</Td>
                  <Td><input className={`${inputCls} w-20`} type="number" min="1" step="1" value={c.quantity} onChange={(e) => setCart(cart.map((x, j) => (j === i ? { ...x, quantity: e.target.value } : x)))} /></Td>
                  <Td><input className={`${inputCls} w-20`} type="number" min="0" max="100" step="0.5" value={c.discount_percent} onChange={(e) => setCart(cart.map((x, j) => (j === i ? { ...x, discount_percent: e.target.value } : x)))} /></Td>
                  <Td>{ql.map((l) => <div key={l.batch_number} className="text-xs">{l.batch_number} × {qty(l.quantity)} · exp {date(l.expiry_date)}</div>)}</Td>
                  <Td>{ql[0] ? `${qty(ql[0].gst_rate)}%` : "—"}</Td>
                  <Td>{money(ql.reduce((s, l) => s + Number(l.line_total), 0))}</Td>
                  <Td><Button variant="ghost" onClick={() => setCart(cart.filter((_, j) => j !== i))}>Remove</Button></Td>
                </tr>
              );
            })}
          </Table>
          <ErrorBox error={quoteError} />
        </Card>
      </div>

      <div className="space-y-4">
        <Card title="Bill">
          {quote ? (
            <dl className="space-y-1 text-sm">
              {([["Taxable value", quote.subtotal], ["Discount", quote.discount_total], ["CGST", quote.cgst_total], ["SGST", quote.sgst_total], ["IGST", quote.igst_total], ["Round off", quote.round_off]] as const).map(([k, v]) => (
                <div key={k} className="flex justify-between"><dt className="text-slate-500">{k}</dt><dd>{money(v)}</dd></div>
              ))}
              <div className="flex justify-between border-t border-slate-200 pt-2 text-lg font-semibold"><dt>Total</dt><dd>{money(quote.grand_total)}</dd></div>
              <p className="text-xs text-slate-500">MRP is GST-inclusive; tax is computed by the server.</p>
            </dl>
          ) : (
            <p className="text-sm text-slate-500">Add items to see the bill.</p>
          )}
        </Card>
        {quote?.prescription_required && (
          <Card title="Prescription (required for scheduled drugs)">
            <div className="space-y-2">
              <Field label="Prescription reference"><input className={inputCls} value={rx.prescription_reference} onChange={(e) => setRx({ ...rx, prescription_reference: e.target.value })} /></Field>
              <Field label="Doctor name"><input className={inputCls} value={rx.doctor_name} onChange={(e) => setRx({ ...rx, doctor_name: e.target.value })} /></Field>
            </div>
          </Card>
        )}
        <Card title="Customer & payment">
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <Field label="Customer name"><input className={inputCls} value={customer.name} onChange={(e) => setCustomer({ ...customer, name: e.target.value })} /></Field>
              <Field label="Mobile"><input className={inputCls} value={customer.phone} onChange={(e) => setCustomer({ ...customer, phone: e.target.value })} /></Field>
            </div>
            <Field label="Payment method">
              <select className={inputCls} value={method} onChange={(e) => setMethod(e.target.value as (typeof METHODS)[number])}>
                {METHODS.map((m) => <option key={m} value={m}>{m.toUpperCase()}</option>)}
              </select>
            </Field>
            {(method === "upi" || method === "card") && <Field label="Transaction reference"><input className={inputCls} value={reference} onChange={(e) => setReference(e.target.value)} /></Field>}
            <ErrorBox error={error} />
            <Button className="w-full" disabled={!quote || busy} onClick={() => void checkout()}>{busy ? "Saving…" : `Complete sale${quote ? ` · ${money(quote.grand_total)}` : ""}`}</Button>
            {done && (
              <div className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">
                Invoice {done.invoice_number} saved ({money(done.grand_total)}).{" "}
                <button className="underline" onClick={() => void openInvoice(done.id)}>Open PDF</button>
              </div>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
