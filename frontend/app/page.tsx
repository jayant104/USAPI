"use client";

import { useEffect, useState } from "react";

type Website = { id: string; slug: string; name: string; domain: string; status: string };
type SessionItem = { id: string; website_id: string; label: string; status: string; cookie_count: number };
type Verification = { id: string; website_id: string; session_id: string; status: string; verification_type: string; target_url: string };
type ApiKeyItem = { id: string; name: string; prefix: string; is_admin: boolean; is_active: boolean };

export default function DashboardPage() {
  const [serverUrl, setServerUrl] = useState(process.env.NEXT_PUBLIC_USAPI_URL || "http://localhost:8000");
  const [apiKey, setApiKey] = useState("");
  const [websites, setWebsites] = useState<Website[]>([]);
  const [sessions, setSessions] = useState<SessionItem[]>([]);
  const [verifications, setVerifications] = useState<Verification[]>([]);
  const [keys, setKeys] = useState<ApiKeyItem[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    const savedUrl = localStorage.getItem("usapi_url");
    const savedKey = localStorage.getItem("usapi_key");
    if (savedUrl) setServerUrl(savedUrl);
    if (savedKey) setApiKey(savedKey);
  }, []);

  async function loadAll(url = serverUrl, key = apiKey) {
    if (!key) return;
    setError("");
    localStorage.setItem("usapi_url", url);
    localStorage.setItem("usapi_key", key);
    const headers = { Authorization: `Bearer ${key}` };
    try {
      const [w, s, v, k] = await Promise.all([
        fetch(`${url}/v1/websites`, { headers }),
        fetch(`${url}/v1/sessions`, { headers }),
        fetch(`${url}/v1/verifications`, { headers }),
        fetch(`${url}/v1/keys`, { headers }),
      ]);
      if (!w.ok) throw new Error(`Auth failed (${w.status})`);
      setWebsites(await w.json());
      setSessions(await s.json());
      setVerifications(await v.json());
      if (k.ok) setKeys(await k.json());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to connect");
    }
  }

  async function createScopedKey() {
    const name = prompt("Name for new API key:", "ai-agent-key");
    if (!name) return;
    const res = await fetch(`${serverUrl}/v1/keys`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` },
      body: JSON.stringify({ name, allowed_websites: ["*"], rate_limit_rpm: 120 }),
    });
    const data = await res.json();
    if (res.ok) {
      alert(`Save this key now (shown once):\n${data.raw_key}`);
      loadAll();
    }
  }

  async function revokeSession(id: string) {
    await fetch(`${serverUrl}/v1/sessions/${id}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${apiKey}` },
    });
    loadAll();
  }

  return (
    <main className="wrap">
      <div className="topbar">
        <div>
          <div className="brand">USAPI Control Panel</div>
          <div style={{ color: "var(--muted)", fontSize: 13 }}>
            Universal Session-to-API Platform • Fast HTTP + Playwright + MCP
          </div>
        </div>
        <div className="authbar">
          <input value={serverUrl} onChange={(e) => setServerUrl(e.target.value)} placeholder="http://localhost:8000" />
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="usapi_live_..." />
          <button onClick={() => loadAll()}>Connect</button>
        </div>
      </div>

      {error && <div className="card" style={{ borderColor: "var(--danger)", marginBottom: 16 }}>{error}</div>}

      <div className="grid">
        <div className="card"><div className="stat-label">Connected Websites</div><div className="stat-val">{websites.length}</div></div>
        <div className="card"><div className="stat-label">Active Sessions</div><div className="stat-val">{sessions.filter((s) => s.status === "active").length}</div></div>
        <div className="card"><div className="stat-label">Pending Verifications</div><div className="stat-val">{verifications.filter((v) => v.status === "pending").length}</div></div>
        <div className="card"><div className="stat-label">API Keys</div><div className="stat-val">{keys.filter((k) => k.is_active).length}</div></div>
      </div>

      <section className="section card">
        <h2>Connected Websites &amp; Auto-APIs</h2>
        <table>
          <thead><tr><th>Name</th><th>Slug</th><th>Domain</th><th>OpenAPI</th></tr></thead>
          <tbody>
            {websites.map((w) => (
              <tr key={w.id}>
                <td>{w.name}</td>
                <td><code>{w.slug}</code></td>
                <td>{w.domain}</td>
                <td><a href={`${serverUrl}/v1/site/${w.slug}/openapi.json`} target="_blank">openapi.json</a></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="section card">
        <h2>Encrypted Sessions</h2>
        <table>
          <thead><tr><th>Label</th><th>Status</th><th>Cookies</th><th>Action</th></tr></thead>
          <tbody>
            {sessions.map((s) => (
              <tr key={s.id}>
                <td>{s.label}</td>
                <td><span className={`pill ${s.status}`}>{s.status}</span></td>
                <td>{s.cookie_count}</td>
                <td><button className="danger" onClick={() => revokeSession(s.id)}>Revoke</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="section card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>API Keys</h2>
          <button onClick={createScopedKey}>+ Create Key</button>
        </div>
        <table>
          <thead><tr><th>Name</th><th>Prefix</th><th>Role</th><th>Status</th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id}>
                <td>{k.name}</td>
                <td><code>{k.prefix}...</code></td>
                <td>{k.is_admin ? "Admin" : "Scoped"}</td>
                <td>{k.is_active ? "Active" : "Revoked"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </main>
  );
}
