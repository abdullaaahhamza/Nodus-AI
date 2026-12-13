import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, ErrorBox, Field, inputCls, Table, Td } from "../components/ui";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { dateTime } from "../lib/format";
import { useApi } from "../lib/hooks";

interface Approval { id: string; workflow_id: string | null; subject_type: string; subject_id: string; summary: string; status: string; created_at: string }
interface Log { node: string; status: string; duration_ms: number; error: string | null; output: Record<string, unknown> }
interface Workflow {
  id: string; status: string; steps_executed: number; error: string | null; created_at: string; finished_at: string | null;
  state: { drafts?: { id: string; number: string; total: string }[]; skipped?: { medicine_name?: string; reason: string }[]; selected?: number; outcome?: string };
  logs?: Log[];
}

const tone = (s: string) => (s === "completed" ? "green" : s === "failed" || s === "rejected" ? "red" : s === "awaiting_approval" ? "amber" : "slate");

export default function Agents() {
  const { can } = useAuth();
  const approvals = useApi<Approval[]>("/agents/approvals?status=pending");
  const workflows = useApi<Workflow[]>(can("agent:run") ? "/agents/workflows" : null);
  const [last, setLast] = useState<Workflow | null>(null);
  const [opts, setOpts] = useState({ budget_inr: "", only_urgent: true });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const wf = await api<Workflow>("/agents/workflows/procurement", {
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: { budget_inr: opts.budget_inr || undefined, only_urgent: opts.only_urgent },
      });
      setLast(wf);
      void approvals.reload();
      void workflows.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function decide(id: string, approve: boolean) {
    setError(null);
    try {
      await api(`/agents/approvals/${id}/decision`, { body: { approve } });
      void approvals.reload();
      void workflows.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className="space-y-6">
      <h1 className="text-xl font-semibold">Agents & Approvals</h1>
      <ErrorBox error={error} />
      <Card title="Pending approvals">
        <Table head={["Requested", "Item", "Summary", ""]} empty={(approvals.data ?? []).length === 0}>
          {approvals.data?.map((a) => (
            <tr key={a.id}>
              <Td>{dateTime(a.created_at)}</Td>
              <Td>{a.subject_type === "purchase_order" ? <Link className="text-brand-600 hover:underline" to={`/purchase-orders/${a.subject_id}`}>Review PO</Link> : a.subject_type}</Td>
              <Td className="max-w-lg text-sm">{a.summary}</Td>
              <Td><div className="flex gap-1"><Button onClick={() => void decide(a.id, true)}>Approve</Button><Button variant="danger" onClick={() => void decide(a.id, false)}>Reject</Button></div></Td>
            </tr>
          ))}
        </Table>
      </Card>

      {can("agent:run") && (
        <Card title="Procurement agent">
          <p className="mb-3 text-sm text-slate-600">
            Checks forecast freshness, recalculates reorder quantities, groups them by supplier and drafts purchase orders. Every draft waits for a person with purchase approval rights; the agent cannot approve, submit or send orders.
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Budget ₹ (optional)"><input className={`${inputCls} w-36`} type="number" min="1" value={opts.budget_inr} onChange={(e) => setOpts({ ...opts, budget_inr: e.target.value })} /></Field>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={opts.only_urgent} onChange={(e) => setOpts({ ...opts, only_urgent: e.target.checked })} /> Only items at or below reorder point</label>
            <Button disabled={busy} onClick={() => void start()}>{busy ? "Running…" : "Run procurement agent"}</Button>
          </div>
          {last && <WorkflowView wf={last} />}
        </Card>
      )}

      {workflows.data && (
        <Card title="Recent runs">
          <Table head={["Started", "Status", "Steps", "Drafts", "Error"]} empty={workflows.data.length === 0}>
            {workflows.data.map((w) => (
              <tr key={w.id}><Td>{dateTime(w.created_at)}</Td><Td><Badge tone={tone(w.status)}>{w.status.replace("_", " ")}</Badge></Td><Td>{w.steps_executed}</Td><Td>{w.state.drafts?.length ?? 0}</Td><Td className="text-xs text-red-700">{w.error}</Td></tr>
            ))}
          </Table>
        </Card>
      )}
    </div>
  );
}

function WorkflowView({ wf }: { wf: Workflow }) {
  return (
    <div className="mt-4 space-y-2 text-sm">
      <div>Result: <Badge tone={tone(wf.status)}>{wf.status.replace("_", " ")}</Badge> {wf.error && <span className="text-red-700">{wf.error}</span>}</div>
      {wf.state.drafts && wf.state.drafts.length > 0 && (
        <div>Drafted: {wf.state.drafts.map((d) => <Link key={d.id} className="mr-2 text-brand-600 hover:underline" to={`/purchase-orders/${d.id}`}>{d.number}</Link>)}</div>
      )}
      {wf.state.skipped && wf.state.skipped.length > 0 && (
        <details><summary className="cursor-pointer text-slate-500">{wf.state.skipped.length} item(s) not ordered</summary>
          <ul className="ml-4 list-disc text-xs text-slate-600">{wf.state.skipped.map((s, i) => <li key={i}>{s.medicine_name ?? "item"}: {s.reason}</li>)}</ul>
        </details>
      )}
      {wf.logs && (
        <ol className="flex flex-wrap gap-1 text-xs">
          {wf.logs.map((l, i) => <li key={i}><Badge tone={l.status === "ok" ? "green" : "red"}>{l.node} · {l.duration_ms} ms</Badge></li>)}
        </ol>
      )}
    </div>
  );
}
