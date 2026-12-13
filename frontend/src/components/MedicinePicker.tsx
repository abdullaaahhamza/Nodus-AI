import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { inputCls } from "./ui";

export interface MedicineLite {
  id: string;
  sku: string;
  brand_name: string;
  generic_name: string;
  strength: string | null;
  gst_rate: string;
  requires_prescription?: boolean;
  schedule?: string | null;
}

/** Debounced typeahead over /medicines/search (name, generic, SKU or exact barcode). */
export default function MedicinePicker({ onPick, placeholder = "Search medicine, SKU or scan barcode" }: { onPick: (m: MedicineLite) => void; placeholder?: string }) {
  const [q, setQ] = useState("");
  const [results, setResults] = useState<MedicineLite[]>([]);
  useEffect(() => {
    if (q.trim().length < 2) {
      setResults([]);
      return;
    }
    const t = setTimeout(async () => {
      try {
        setResults(await api<MedicineLite[]>(`/medicines/search?q=${encodeURIComponent(q.trim())}&limit=10`));
      } catch {
        setResults([]);
      }
    }, 200);
    return () => clearTimeout(t);
  }, [q]);

  return (
    <div className="relative">
      <input
        className={inputCls}
        value={q}
        placeholder={placeholder}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && results[0]) {
            e.preventDefault();
            onPick(results[0]);
            setQ("");
          }
        }}
      />
      {results.length > 0 && (
        <ul className="absolute z-10 mt-1 max-h-72 w-full overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg">
          {results.map((m) => (
            <li key={m.id}>
              <button
                type="button"
                className="block w-full px-3 py-2 text-left text-sm hover:bg-slate-50"
                onClick={() => {
                  onPick(m);
                  setQ("");
                }}
              >
                <span className="font-medium">{m.brand_name}</span> {m.strength && <span className="text-slate-500">{m.strength}</span>}
                <div className="text-xs text-slate-500">{m.generic_name} · {m.sku}</div>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
