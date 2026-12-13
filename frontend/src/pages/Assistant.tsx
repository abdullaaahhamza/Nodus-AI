import { useEffect, useRef, useState, type FormEvent } from "react";
import { Badge, Button, Card, ErrorBox, inputCls } from "../components/ui";
import { api } from "../lib/api";
import { dateTime } from "../lib/format";
import { useApi } from "../lib/hooks";

interface ToolCall { tool: string; status: string; arguments: Record<string, unknown>; summary: string }
interface Citation { title: string; chunk: number; text: string }
interface Msg { id?: string; role: "user" | "assistant"; content: string; provider?: string | null; data?: { tool_calls?: ToolCall[]; citations?: Citation[] } }
interface ChatOut { conversation_id: string; message_id: string; answer: string; provider: string; generated_by_llm: boolean; tool_calls: ToolCall[]; citations: Citation[] }
interface Conv { id: string; title: string; updated_at: string }

const SUGGESTIONS = [
  "Which medicines are at high risk of stocking out?",
  "What stock expires in the next 60 days?",
  "Compare this month's sales with the previous month",
  "Which suppliers deliver late?",
  "What should I reorder this week?",
];

export default function Assistant() {
  const status = useApi<{ mode: string; provider: string | null; model: string | null; note?: string }>("/assistant/status");
  const convs = useApi<Conv[]>("/assistant/conversations");
  const [convId, setConvId] = useState<string | null>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Braces matter: newer browsers return a Promise from scrollIntoView, which React would treat as a cleanup.
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [msgs]);

  async function open(id: string) {
    const c = await api<{ messages: Msg[] }>(`/assistant/conversations/${id}`);
    setConvId(id);
    setMsgs(c.messages);
  }

  async function send(text: string) {
    if (!text.trim()) return;
    setBusy(true);
    setError(null);
    setMsgs((m) => [...m, { role: "user", content: text }]);
    setInput("");
    try {
      const out = await api<ChatOut>("/assistant/chat", { body: { message: text, conversation_id: convId ?? undefined } });
      setConvId(out.conversation_id);
      setMsgs((m) => [...m, { id: out.message_id, role: "assistant", content: out.answer, provider: out.provider, data: { tool_calls: out.tool_calls, citations: out.citations } }]);
      void convs.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-4">
      <Card title="Conversations" className="lg:col-span-1" actions={<Button variant="ghost" onClick={() => { setConvId(null); setMsgs([]); }}>New</Button>}>
        <ul className="space-y-1">
          {convs.data?.map((c) => (
            <li key={c.id}>
              <button className={`w-full rounded-lg px-2 py-1.5 text-left text-sm ${c.id === convId ? "bg-brand-50 text-brand-700" : "hover:bg-slate-50"}`} onClick={() => void open(c.id)}>
                <div className="truncate">{c.title}</div>
                <div className="text-xs text-slate-400">{dateTime(c.updated_at)}</div>
              </button>
            </li>
          ))}
        </ul>
      </Card>
      <div className="flex flex-col gap-4 lg:col-span-3">
        <div className="flex items-center justify-between">
          <h1 className="text-xl font-semibold">Nodus Assistant</h1>
          {status.data && (status.data.mode === "llm" ? <Badge tone="blue">{status.data.provider === "openrouter" ? "OpenRouter" : "Claude"} · {status.data.model}</Badge> : <Badge tone="amber">Rule-based mode (no LLM configured)</Badge>)}
        </div>
        <p className="text-xs text-slate-500">Answers come from your own data through permission-checked reports. The assistant cannot approve, buy or change anything, and does not give clinical or substitution advice.</p>
        <div className="min-h-[50vh] flex-1 space-y-4 overflow-y-auto rounded-xl border border-slate-200 bg-white p-4">
          {msgs.length === 0 && (
            <div className="flex flex-wrap gap-2">
              {SUGGESTIONS.map((s) => <Button key={s} variant="secondary" onClick={() => void send(s)}>{s}</Button>)}
            </div>
          )}
          {msgs.map((m, i) => (
            <div key={m.id ?? i} className={m.role === "user" ? "flex justify-end" : ""}>
              <div className={`max-w-[85%] rounded-xl px-3 py-2 text-sm ${m.role === "user" ? "bg-brand-600 text-white" : "bg-slate-50"}`}>
                <div className="whitespace-pre-wrap">{m.content}</div>
                {m.role === "assistant" && (m.data?.tool_calls?.length ?? 0) > 0 && (
                  <details className="mt-2 text-xs text-slate-500">
                    <summary className="cursor-pointer">Sources: {m.data!.tool_calls!.map((t) => t.tool).join(", ")}</summary>
                    {m.data!.tool_calls!.map((t, j) => (
                      <div key={j} className="mt-1"><Badge tone={t.status === "ok" ? "green" : "red"}>{t.status}</Badge> <code>{t.tool}</code> {JSON.stringify(t.arguments)}</div>
                    ))}
                    {m.data?.citations?.map((c, j) => <div key={j} className="mt-1">[{j + 1}] {c.title}, part {c.chunk + 1}</div>)}
                  </details>
                )}
              </div>
            </div>
          ))}
          {busy && <div className="text-sm text-slate-400">Thinking…</div>}
          <div ref={end} />
        </div>
        <ErrorBox error={error} />
        <form className="flex gap-2" onSubmit={(e: FormEvent) => { e.preventDefault(); void send(input); }}>
          <input className={inputCls} value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask about stock, expiry, sales, suppliers, forecasts…" maxLength={4000} />
          <Button disabled={busy || !input.trim()}>Send</Button>
        </form>
      </div>
    </div>
  );
}
