import { useState, type ChangeEvent, type FormEvent } from "react";
import { Link, Navigate } from "react-router-dom";
import { Button, ErrorBox, Field, inputCls } from "../components/ui";
import { useAuth } from "../lib/auth";

export default function Register() {
  const { me, register } = useAuth();
  const [f, setF] = useState({ organization_name: "", full_name: "", email: "", phone: "", password: "", branch_name: "Main Branch", state: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (me) return <Navigate to="/" replace />;
  const set = (k: keyof typeof f) => (e: ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await register({ ...f, phone: f.phone || undefined, state: f.state || undefined });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-md space-y-3 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <h1 className="text-xl font-bold text-brand-700">Create your pharmacy workspace</h1>
        <p className="text-sm text-slate-500">Starts a 14-day trial. No sample data is added to your account.</p>
        <ErrorBox error={error} />
        <Field label="Pharmacy name"><input className={inputCls} value={f.organization_name} onChange={set("organization_name")} required /></Field>
        <Field label="Your name"><input className={inputCls} value={f.full_name} onChange={set("full_name")} required /></Field>
        <Field label="Work email"><input className={inputCls} type="email" value={f.email} onChange={set("email")} required /></Field>
        <Field label="Mobile (optional)"><input className={inputCls} value={f.phone} onChange={set("phone")} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="First branch"><input className={inputCls} value={f.branch_name} onChange={set("branch_name")} required /></Field>
          <Field label="State"><input className={inputCls} value={f.state} onChange={set("state")} /></Field>
        </div>
        <Field label="Password (10+ characters; 3 of lowercase, uppercase, digits, symbols)"><input className={inputCls} type="password" autoComplete="new-password" value={f.password} onChange={set("password")} required minLength={10} /></Field>
        <Button className="w-full" disabled={busy}>{busy ? "Creating…" : "Create account"}</Button>
        <p className="text-center text-sm text-slate-500">Already registered? <Link className="text-brand-600 hover:underline" to="/login">Sign in</Link></p>
      </form>
    </div>
  );
}
