"use client";

import { useEffect, useState } from "react";

type VerificationEvent = {
  type: string;
  id: string;
  token: string;
  verification_url: string;
  verification_type: string;
  target_url: string;
};

export default function VerificationAutoPopup() {
  const [activeJob, setActiveJob] = useState<VerificationEvent | null>(null);
  const [serverUrl, setServerUrl] = useState("http://localhost:8000");

  useEffect(() => {
    const base =
      (typeof window !== "undefined" && localStorage.getItem("usapi_url")) ||
      process.env.NEXT_PUBLIC_USAPI_URL ||
      "http://localhost:8000";
    setServerUrl(base);

    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let closed = false;

    function connect() {
      if (closed) return;
      const wsBase = base.replace(/^http:/i, "ws:").replace(/^https:/i, "wss:");
      ws = new WebSocket(`${wsBase}/v1/verifications/events`);

      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as VerificationEvent;
          if (msg.type === "verification_required" && msg.token) {
            setActiveJob(msg);
          } else if (msg.type === "verification_completed") {
            setActiveJob((prev) => (prev && prev.token === msg.token ? null : prev));
          }
        } catch {
          // ignore malformed messages
        }
      };

      ws.onclose = () => {
        if (!closed) {
          reconnectTimer = setTimeout(connect, 3000);
        }
      };
      ws.onerror = () => {
        ws?.close();
      };
    }

    connect();
    return () => {
      closed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, []);

  if (!activeJob) return null;

  return (
    <div
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 9999,
        background: "rgba(2, 6, 23, 0.88)",
        backdropFilter: "blur(6px)",
        display: "flex",
        flexDirection: "column",
        padding: "16px",
        gap: "10px",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          background: "#1e293b",
          color: "#f8fafc",
          padding: "10px 16px",
          borderRadius: "10px",
          border: "1px solid #38bdf8",
        }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
          <strong style={{ color: "#38bdf8", fontSize: "15px" }}>
            Human Verification Required ({activeJob.verification_type})
          </strong>
          <span style={{ fontSize: "12px", color: "#94a3b8" }}>{activeJob.target_url}</span>
        </div>
        <button
          type="button"
          onClick={() => setActiveJob(null)}
          style={{
            background: "#334155",
            color: "#f8fafc",
            border: "none",
            borderRadius: "8px",
            padding: "8px 14px",
            cursor: "pointer",
            fontWeight: 600,
          }}
        >
          Close
        </button>
      </div>
      <iframe
        title="USAPI Live Verification"
        src={`${serverUrl}/verify/${activeJob.token}`}
        style={{
          flex: 1,
          width: "100%",
          border: "1px solid #334155",
          borderRadius: "10px",
          background: "#0f172a",
        }}
      />
    </div>
  );
}
