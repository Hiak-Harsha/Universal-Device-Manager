import React, { useEffect, useState } from "react";

interface Device {
  id: string;
  name: string;
  platform: string;
  connection_method: string;
  status: string;
  approved: boolean;
  revoked: boolean;
}

interface AuditEntry {
  task_id: string;
  target_device: string;
  actual_action: string;
  approval_status: string;
  result: string;
  timestamp: string;
}

const API_BASE = "http://127.0.0.1:8000";

export default function App() {
  const [devices, setDevices] = useState<Device[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [prompt, setPrompt] = useState("");
  const [responseMsg, setResponseMsg] = useState<string>("");

  async function refresh() {
    const [dRes, aRes] = await Promise.all([
      fetch(`${API_BASE}/api/devices`),
      fetch(`${API_BASE}/api/audit?limit=20`),
    ]);
    if (dRes.ok) setDevices(await dRes.json());
    if (aRes.ok) setAudit(await aRes.json());
  }

  useEffect(() => {
    refresh().catch(() => {});
  }, []);

  async function handleAsk(approved: boolean) {
    setResponseMsg("Planning...");
    const res = await fetch(`${API_BASE}/api/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request: prompt, approved }),
    });
    const data = await res.json();
    setResponseMsg(JSON.stringify(data, null, 2));
    await refresh();
  }

  return (
    <div style={{ fontFamily: "system-ui, sans-serif", maxWidth: 1000, margin: "2rem auto", padding: "0 1rem" }}>
      <h1>Universal AI Device Administrator (UADA)</h1>
      <section style={{ marginBottom: "2rem" }}>
        <h2>Devices ({devices.length})</h2>
        <table style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "2px solid #cbd5e1" }}>
              <th>ID</th><th>Name</th><th>Platform</th><th>Method</th><th>Status</th><th>Approved</th>
            </tr>
          </thead>
          <tbody>
            {devices.map((d) => (
              <tr key={d.id} style={{ borderBottom: "1px solid #e2e8f0" }}>
                <td>{d.id}</td>
                <td>{d.name}</td>
                <td>{d.platform}</td>
                <td>{d.connection_method}</td>
                <td>{d.status}</td>
                <td>{d.approved ? "Yes" : "No"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section style={{ marginBottom: "2rem" }}>
        <h2>AI Planner &amp; Policy-Controlled Execution</h2>
        <div style={{ display: "flex", gap: "0.5rem" }}>
          <input
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="e.g. Diagnose touchpad on device_02"
            style={{ flex: 1, padding: "0.5rem" }}
          />
          <button onClick={() => handleAsk(false)}>Plan / Run Read-Only</button>
          <button onClick={() => handleAsk(true)}>Approve &amp; Execute</button>
        </div>
        {responseMsg && (
          <pre style={{ background: "#f1f5f9", padding: "1rem", marginTop: "1rem", overflowX: "auto" }}>
            {responseMsg}
          </pre>
        )}
      </section>

      <section>
        <h2>Recent Audit Log</h2>
        <ul>
          {audit.map((a) => (
            <li key={a.task_id}>
              <strong>{a.task_id}</strong> &mdash; {a.target_device} | {a.actual_action} | {a.approval_status} | {a.result}
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
