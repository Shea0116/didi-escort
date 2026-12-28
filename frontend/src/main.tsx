import { StrictMode, useCallback, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { PatientVisits } from "./escort/PatientVisits";
import { FamilyVisits, StaffVisits } from "./escort/VisitBoards";
import { VisitShell } from "./escort/VisitShell";
import type { EscortFetch } from "./escort/api";
import signInPhoto from "./escort/escort-companionship.webp";

type Portal = "patient" | "staff" | "family";

interface Session {
  accessToken: string;
  refreshToken?: string;
  role?: "admin" | "companion" | "guardian";
  name?: string;
}

interface LoginResponse {
  access_token: string;
  refresh_token?: string;
  principal?: { kind: "staff" | "guardian"; name: string; role: Session["role"] };
}

const portals = {
  patient: { path: "/pad/", heading: "预约就医陪诊" },
  staff: { path: "/console/", heading: "陪诊工作台" },
  family: { path: "/family/", heading: "家人陪诊进度" },
} as const;

function storedSession(key: string): Session | null {
  try {
    const raw = sessionStorage.getItem(key);
    return raw ? JSON.parse(raw) as Session : null;
  } catch {
    return null;
  }
}

function LoginForm({ portal, onLogin }: { portal: Portal; onLogin: (next: Session) => void }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPending(true);
    setError("");
    const fields = new FormData(event.currentTarget);
    const device = portal === "patient";
    try {
      const response = await fetch(device ? "/api/device-sessions" : "/api/sessions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(device
          ? { device_id: String(fields.get("device")).trim() }
          : { phone: String(fields.get("phone")).trim(), password: fields.get("password") }),
      });

      if (!response.ok) {
        const failure = await response.json().catch(() => null);
        throw new Error(typeof failure?.detail === "string" ? failure.detail : "登录失败，请检查演示凭证后重试。");
      }
      const data = await response.json() as LoginResponse;
      if (!device && data.principal?.kind !== (portal === "staff" ? "staff" : "guardian")) {
        throw new Error("此账号属于另一个入口，请从顶部切换后登录。");
      }
      onLogin({
        accessToken: data.access_token,
        refreshToken: data.refresh_token,
        role: data.principal?.role,
        name: data.principal?.name,
      });
    } catch (cause) {
      setError(cause instanceof Error && !(cause instanceof TypeError) ? cause.message : "暂时无法连接后端，请稍后重试。");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="escort-signin">
      <img className="escort-signin-photo" src={signInPhoto} alt="" width={1448} height={1086} />
      <form className="escort-form escort-signin-form" onSubmit={(event) => void submit(event)}>
        <header>
          <h1>{portals[portal].heading}</h1>
          <p className="escort-muted">{portal === "patient"
            ? "此入口模拟滴滴 App 陪诊预约。请使用初始化生成的演示设备编号。"
            : "请使用教学账号的手机号和密码登录。"}</p>
        </header>
        {portal === "patient"
          ? <label>演示设备编号<input name="device" required maxLength={36} autoComplete="off" /></label>
          : <>
              <label>手机号<input name="phone" type="tel" required maxLength={32} autoComplete="username" /></label>
              <label>密码<input name="password" type="password" required maxLength={72} autoComplete="current-password" /></label>
            </>}
        {error && <p role="alert" className="escort-error">{error}</p>}
        <button className="escort-button escort-button--primary" type="submit" disabled={pending}>
          {pending ? "登录中…" : "登录"}
        </button>
      </form>
    </div>
  );
}

function App({ portal }: { portal: Portal }) {
  const key = `didi-escort-${portal}`;
  const [session, setSession] = useState(() => storedSession(key));
  const refresh = useRef<Promise<string | null> | null>(null);

  const updateSession = useCallback((value: Session | null) => {
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
    setSession(value);
  }, [key]);

  const send = useCallback<EscortFetch>(async (path, init) => {
    const dispatch = (token: string) => {
      const headers = new Headers(init?.headers);
      headers.set("Authorization", `Bearer ${token}`);
      return fetch(path, { ...init, headers });
    };

    const active = storedSession(key);
    if (active === null) return new Response(null, { status: 401 });
    const response = await dispatch(active.accessToken);
    if (response.status !== 401) return response;
    if (!active.refreshToken) {
      updateSession(null);
      return response;
    }

    const latest = storedSession(key);
    if (latest?.accessToken && latest.accessToken !== active.accessToken) {
      return dispatch(latest.accessToken);
    }

    const refreshToken = active.refreshToken;
    if (!refresh.current) {
      refresh.current = (async () => {
        const refreshed = await fetch("/api/sessions/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
        if (storedSession(key)?.refreshToken !== refreshToken) return null;
        if (refreshed.status === 401) {
          updateSession(null);
          return null;
        }
        if (!refreshed.ok) return null;
        const { access_token: accessToken } = await refreshed.json() as LoginResponse;
        if (storedSession(key)?.refreshToken !== refreshToken) return null;
        updateSession({ ...active, accessToken });
        return accessToken;
      })().finally(() => { refresh.current = null; });
    }
    const newToken = await refresh.current;
    return newToken ? dispatch(newToken) : response;
  }, [key, updateSession]);

  return (
    <VisitShell section={portals[portal].path} onLogout={session ? () => updateSession(null) : undefined}>
      {!session && <LoginForm portal={portal} onLogin={updateSession} />}
      {session && portal === "patient" && <PatientVisits send={send} />}
      {session && portal === "staff" && <StaffVisits send={send} name={session.name ?? ""} isAdmin={session.role === "admin"} />}
      {session && portal === "family" && <FamilyVisits send={send} />}
    </VisitShell>
  );
}

const root = document.getElementById("root")!;
const portal = root.dataset.portal as Portal;
createRoot(root).render(<StrictMode><App portal={portal} /></StrictMode>);
