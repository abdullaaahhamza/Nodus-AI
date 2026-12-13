import { useState } from "react";
import { Badge, Button, Card, ErrorBox, Field, inputCls, Loading, riskTone, Table, Td } from "../components/ui";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { date, dateTime, money, pct, qty } from "../lib/format";
import { useApi, useLocations } from "../lib/hooks";

type Metrics = Record<string, { mae?: number; wape?: number; mase?: number; bias?: number; coverage_p10_p90?: number } | null>;
interface ModelRow { id: string; version: string; algorithm: string; status: string; trained_at: string; metrics: { validation: Metrics; test: Metrics }; trained_on_demo_data: boolean; data_summary: Record<string, unknown> }
interface Stockout { location_id: string; medicine_id: string; medicine_name: string; saleable_stock: string; lead_time_days: number; probability: number; risk_level: string; days_until_stockout: number | null; recommended_action: string }
interface Expiry { batch_id: string; batch_number: string; medicine_name: string; quantity: string; days_to_expiry: number; expected_unsold_qty: string; risk_probability: number; value_at_risk: string; recommended_action: string }
interface Rec { id: string; medicine_name: string; location_id: string; recommended_qty: string; current_stock: string; reorder_point: string; safety_stock: string; estimated_cost: string; order_by_date: string | null; rationale: string; constraints_applied: string[] }
interface Anomaly { id: string; category: string; score: number; explanation: string; location_id: string | null; review_status: string; created_at: string }

const TABS = ["Stockout risk", "Expiry risk", "Reorder recommendations", "Anomalies"] as const;

export default function AIInsights() {
  const { can } = useAuth();
  const locations = useLocations();
  const locName = (id: string | null) => locations.data?.find((l) => l.id === id)?.name ?? "";
  const [tab, setTab] = useState<(typeof TABS)[number]>("Stockout risk");
  const models = useApi<ModelRow[]>("/ai/models");
  const stockout = useApi<{ run_id: string | null; items: Stockout[] }>("/ai/stockout-prediction");
  const expiry = useApi<{ run_id: string | null; items: Expiry[] }>("/ai/expiry-risk?min_probability=0.2");
  const recs = useApi<Rec[]>("/ai/recommendations");
  const anomalies = useApi<Anomaly[]>("/ai/anomalies?review_status=open");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [budget, setBudget] = useState("");
  const [serviceLevel, setServiceLevel] = useState("0.95");
  const champion = models.data?.find((m) => m.status === "champion") ?? models.data?.[0];

  async function run(label: string, path: string, body: unknown, after: () => void) {
    setBusy(label);
    setError(null);
    try {
      await api(path, { body });
      after();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function review(id: string, review_status: string) {
    await api(`/ai/anomalies/${id}/review`, { body: { review_status } });
    void anomalies.reload();
  }

  const champTest = champion ? Object.entries(champion.metrics.test ?? {}).find(([k]) => champion.algorithm.includes(k))?.[1] ?? null : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">AI Insights</h1>
        {can("ai:run") && (
          <div className="flex gap-2">
            <Button disabled={!!busy} onClick={() => void run("forecast", "/ai/forecast/run", {}, () => { void models.reload(); void stockout.reload(); void expiry.reload(); })}>
              {busy === "forecast" ? "Training… (can take a minute)" : "Run demand forecast"}
            </Button>
            <Button variant="secondary" disabled={!!busy} onClick={() => void run("anomalies", "/ai/anomalies/run", {}, () => void anomalies.reload())}>
              {busy === "anomalies" ? "Scanning…" : "Scan for anomalies"}
            </Button>
          </div>
        )}
      </div>
      <ErrorBox error={error} />

      <Card title="Forecast model">
        <Loading show={models.loading && !models.data} />
        {models.data?.length === 0 && <p className="text-sm text-slate-500">No model has been trained yet. Forecasts need sales history; run a forecast once you have a few weeks of sales.</p>}
        {champion && (
          <div className="space-y-2 text-sm">
            {champion.trained_on_demo_data && <p className="rounded-lg bg-amber-50 p-2 text-amber-800">Trained on synthetic demo data. Do not use these figures for real purchasing.</p>}
            <div className="flex flex-wrap gap-x-6 gap-y-1">
              <span>Champion: <b>{champion.algorithm}</b> (v{champion.version})</span>
              <span>Trained {dateTime(champion.trained_at)}</span>
              {champTest && <span>Holdout WAPE {pct(champTest.wape ?? null, 1)} · MASE {champTest.mase?.toFixed(2) ?? "—"} · bias {champTest.bias?.toFixed(2) ?? "—"}</span>}
            </div>
            <details>
              <summary className="cursor-pointer text-slate-500">All candidates (validation → test)</summary>
              <Table head={["Model", "Validation WAPE", "Test WAPE", "Test MASE"]}>
                {Object.keys(champion.metrics.validation ?? {}).map((k) => (
                  <tr key={k}><Td>{k}</Td><Td>{pct(champion.metrics.validation[k]?.wape ?? null, 1)}</Td><Td>{pct(champion.metrics.test?.[k]?.wape ?? null, 1)}</Td><Td>{champion.metrics.test?.[k]?.mase?.toFixed(2) ?? "—"}</Td></tr>
                ))}
              </Table>
            </details>
          </div>
        )}
      </Card>

      <div className="flex gap-1 border-b border-slate-200">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === t ? "border-brand-600 font-medium text-brand-700" : "border-transparent text-slate-500"}`}>{t}</button>
        ))}
      </div>

      {tab === "Stockout risk" && (
        <Card title="Probability of stocking out before a new order can arrive">
          <ErrorBox error={stockout.error} />
          {stockout.data && (
            <Table head={["Medicine", "Location", "Saleable", "Lead time", "Risk", "Cover", "Action"]} empty={stockout.data.items.length === 0}>
              {stockout.data.items.map((s) => (
                <tr key={`${s.location_id}-${s.medicine_id}`}>
                  <Td>{s.medicine_name}</Td><Td>{locName(s.location_id)}</Td><Td>{qty(s.saleable_stock)}</Td><Td>{s.lead_time_days} d</Td>
                  <Td><Badge tone={riskTone(s.risk_level)}>{pct(s.probability)}</Badge></Td>
                  <Td>{s.days_until_stockout != null ? `${s.days_until_stockout} d` : "—"}</Td>
                  <Td className="max-w-xs text-xs text-slate-600">{s.recommended_action}</Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}

      {tab === "Expiry risk" && (
        <Card title="Batches likely to expire before they sell (FEFO + forecast demand)">
          {expiry.data && (
            <Table head={["Medicine", "Batch", "Qty", "Days left", "Expected unsold", "Risk", "Value at risk", "Action"]} empty={expiry.data.items.length === 0}>
              {expiry.data.items.map((e) => (
                <tr key={e.batch_id}>
                  <Td>{e.medicine_name}</Td><Td>{e.batch_number}</Td><Td>{qty(e.quantity)}</Td><Td>{e.days_to_expiry}</Td>
                  <Td>{qty(e.expected_unsold_qty)}</Td><Td><Badge tone={e.risk_probability >= 0.6 ? "red" : "amber"}>{pct(e.risk_probability)}</Badge></Td>
                  <Td>{money(e.value_at_risk)}</Td><Td className="max-w-xs text-xs text-slate-600">{e.recommended_action}</Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}

      {tab === "Reorder recommendations" && (
        <Card
          title="Reorder suggestions (formulas + constraints; a human approves any order)"
          actions={can("ai:run") && (
            <div className="flex items-end gap-2">
              <Field label="Budget ₹ (optional)"><input className={`${inputCls} w-32`} type="number" min="1" value={budget} onChange={(e) => setBudget(e.target.value)} /></Field>
              <Field label="Service level">
                <select className={inputCls} value={serviceLevel} onChange={(e) => setServiceLevel(e.target.value)}>
                  {["0.9", "0.95", "0.98", "0.99"].map((s) => <option key={s} value={s}>{Number(s) * 100}%</option>)}
                </select>
              </Field>
              <Button disabled={!!busy} onClick={() => void run("recs", "/ai/recommendations/run", { budget_inr: budget || undefined, service_level: Number(serviceLevel) }, () => void recs.reload())}>{busy === "recs" ? "Optimising…" : "Recalculate"}</Button>
            </div>
          )}
        >
          {recs.data && (
            <Table head={["Medicine", "Location", "Order qty", "Stock position", "Reorder point", "Safety stock", "Est. cost", "Order by", "Why"]} empty={recs.data.length === 0}>
              {recs.data.map((r) => (
                <tr key={r.id}>
                  <Td>{r.medicine_name}</Td><Td>{locName(r.location_id)}</Td><Td className="font-semibold">{qty(r.recommended_qty)}</Td>
                  <Td>{qty(r.current_stock)}</Td><Td>{qty(r.reorder_point)}</Td><Td>{qty(r.safety_stock)}</Td><Td>{money(r.estimated_cost)}</Td>
                  <Td>{r.order_by_date ? <Badge tone="red">{date(r.order_by_date)}</Badge> : "—"}</Td>
                  <Td className="max-w-sm text-xs text-slate-600">{r.rationale}{r.constraints_applied.length > 0 && <div className="text-slate-400">{r.constraints_applied.join("; ")}</div>}</Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}

      {tab === "Anomalies" && (
        <Card title="Open anomaly flags (statistical outliers to review, not proof of wrongdoing)">
          {anomalies.data && (
            <Table head={["When", "Location", "Category", "Score", "Explanation", ""]} empty={anomalies.data.length === 0}>
              {anomalies.data.map((a) => (
                <tr key={a.id}>
                  <Td>{dateTime(a.created_at)}</Td><Td>{locName(a.location_id)}</Td><Td><Badge>{a.category}</Badge></Td><Td>{a.score.toFixed(2)}</Td>
                  <Td className="max-w-md text-xs">{a.explanation}</Td>
                  <Td>
                    {can("anomaly:review") && (
                      <div className="flex gap-1">
                        <Button variant="secondary" onClick={() => void review(a.id, "confirmed_issue")}>Confirm</Button>
                        <Button variant="ghost" onClick={() => void review(a.id, "false_positive")}>False positive</Button>
                      </div>
                    )}
                  </Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}
    </div>
  );
}
