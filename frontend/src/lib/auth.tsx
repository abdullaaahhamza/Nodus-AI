import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, hasRefreshToken, onSessionEnd, refreshSession, setTokens, type TokenPair } from "./api";

export interface Me {
  id: string;
  email: string;
  full_name: string;
  organization_id: string;
  organization_name: string;
  permissions: string[];
  location_permissions: Record<string, string[]>;
  mfa_enabled: boolean;
}

interface AuthState {
  me: Me | null;
  loading: boolean;
  login: (email: string, password: string, totp?: string) => Promise<void>;
  register: (data: Record<string, unknown>) => Promise<void>;
  logout: () => Promise<void>;
  /** Cosmetic only: hides UI the user cannot use. The API enforces every permission itself. */
  can: (permission: string) => boolean;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  const loadMe = useCallback(async () => setMe(await api<Me>("/auth/me")), []);

  useEffect(() => {
    onSessionEnd(() => {
      setTokens(null);
      setMe(null);
    });
    (async () => {
      try {
        // Retry while the server is unreachable (refreshSession keeps the token on 5xx/network errors); stop as
        // soon as it succeeds or the token is rejected (hasRefreshToken() turns false).
        for (let attempt = 0; hasRefreshToken() && attempt < 20; attempt++) {
          if (await refreshSession()) {
            await loadMe();
            break;
          }
          if (hasRefreshToken()) await new Promise((r) => setTimeout(r, 3000));
        }
      } catch {
        // /auth/me failed: fall through to the login screen
      } finally {
        setLoading(false);
      }
    })();
  }, [loadMe]);

  const value = useMemo<AuthState>(
    () => ({
      me,
      loading,
      login: async (email, password, totp) => {
        setTokens(await api<TokenPair>("/auth/login", { body: { email, password, otp: totp || undefined } }));
        await loadMe();
      },
      register: async (data) => {
        setTokens(await api<TokenPair>("/auth/register", { body: data }));
        await loadMe();
      },
      logout: async () => {
        try {
          await api("/auth/logout", { method: "POST", body: {} });
        } finally {
          setTokens(null);
          setMe(null);
        }
      },
      can: (p) => {
        if (!me) return false;
        if (me.permissions.includes(p)) return true;
        return Object.values(me.location_permissions).some((ps) => ps.includes(p));
      },
    }),
    [me, loading, loadMe],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}
