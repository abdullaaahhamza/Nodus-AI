import { useState, type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { api, type Page } from "../lib/api";
import { useAuth } from "../lib/auth";
import { dateTime } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Badge } from "./ui";

const NAV: { to: string; label: string; perm: string }[] = [
  { to: "/", label: "Dashboard", perm: "report:read" },
  { to: "/pos", label: "Point of Sale", perm: "sales:create" },
  { to: "/inventory", label: "Inventory", perm: "inventory:read" },
  { to: "/purchase-orders", label: "Purchase Orders", perm: "purchase:read" },
  { to: "/ai", label: "AI Insights", perm: "ai:read" },
  { to: "/assistant", label: "Assistant", perm: "assistant:use" },
  { to: "/agents", label: "Agents & Approvals", perm: "agent:approve" },
];

interface Notification {
  id: string;
  title: string;
  body: string;
  severity: string;
  is_read?: boolean;
  created_at: string;
}

export default function Layout({ children }: { children: ReactNode }) {
  const { me, can, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const notes = useApi<Page<Notification>>("/notifications?unread_only=true&page_size=20");
  const unread = notes.data?.total ?? 0;

  return (
    <div className="flex min-h-screen">
      <aside className="hidden w-56 shrink-0 border-r border-slate-200 bg-white md:block">
        <div className="px-4 py-5">
          <div className="text-lg font-bold text-brand-700">Nodus AI</div>
          <div className="truncate text-xs text-slate-500">{me?.organization_name}</div>
        </div>
        <nav className="space-y-0.5 px-2">
          {NAV.filter((n) => can(n.perm)).map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.to === "/"}
              className={({ isActive }) =>
                `block rounded-lg px-3 py-2 text-sm ${isActive ? "bg-brand-50 font-medium text-brand-700" : "text-slate-600 hover:bg-slate-50"}`
              }
            >
              {n.label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-end gap-3 border-b border-slate-200 bg-white px-6 py-3">
          <div className="relative">
            <button className="rounded-lg px-2 py-1 text-sm text-slate-600 hover:bg-slate-100" onClick={() => setOpen((o) => !o)}>
              Alerts {unread > 0 && <Badge tone="red">{unread}</Badge>}
            </button>
            {open && (
              <div className="absolute right-0 z-10 mt-2 max-h-96 w-96 overflow-y-auto rounded-xl border border-slate-200 bg-white p-2 shadow-lg">
                {(notes.data?.items ?? []).length === 0 && <p className="p-3 text-sm text-slate-500">No unread alerts.</p>}
                {notes.data?.items.map((n) => (
                  <button
                    key={n.id}
                    className="block w-full rounded-lg p-2 text-left hover:bg-slate-50"
                    onClick={async () => {
                      await api(`/notifications/${n.id}/read`, { method: "POST" });
                      void notes.reload();
                    }}
                  >
                    <div className="text-sm font-medium">{n.title}</div>
                    <div className="text-xs text-slate-500">{n.body}</div>
                    <div className="text-xs text-slate-400">{dateTime(n.created_at)}</div>
                  </button>
                ))}
              </div>
            )}
          </div>
          <span className="text-sm text-slate-600">{me?.full_name}</span>
          <button className="text-sm text-slate-500 hover:text-slate-800" onClick={() => void logout()}>
            Sign out
          </button>
        </header>
        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
