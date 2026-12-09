import React, { useEffect, useMemo, useState } from "react";

interface SystemInfo {
  hostname: string;
  os_name: string;
  os_version: string;
  architecture: string;
  cpu_cores?: number | null;
  memory_total_mb?: number | null;
}

interface Device {
  id: string;
  name: string;
  platform: "windows" | "linux" | "macos" | "android" | "mock";
  connection_method: string;
  host?: string | null;
  port?: number | null;
  serial?: string | null;
  status: string;
  approved: boolean;
  revoked: boolean;
  system_info?: SystemInfo | null;
}

interface Finding {
  category: string;
  finding: string;
  severity: string;
  probable_cause?: string | null;
  recommended_action?: string | null;
}

interface SoftwarePackage {
  name: string;
  package_id: string;
  version: string;
  source: string;
}

interface AuditEntry {
  task_id: string;
  target_device: string;
  actual_action: string;
  approval_status: string;
  result: string;
  timestamp: string;
}

const API_BASE =
  typeof window !== "undefined" && window.location.port === "8000"
    ? ""
    : "http://127.0.0.1:8000";

const WS_URL =
  typeof window !== "undefined" && window.location.port === "8000"
    ? `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/ws/events`
    : "ws://127.0.0.1:8000/ws/events";

type TabKey = "overview" | "software" | "focus" | "ai";

export default function App() {
  const [devices, setDevices] = useState<Device[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mode, setMode] = useState<"diagnostic" | "assisted" | "autonomous">("autonomous");
  const [watchdogRunning, setWatchdogRunning] = useState(false);
  const [watchdogReport, setWatchdogReport] = useState<any>(null);
  const [tab, setTab] = useState<TabKey>("overview");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const [findings, setFindings] = useState<Finding[]>([]);
  const [inventory, setInventory] = useState<{ hardware: any[]; drivers: any[] } | null>(null);
  const [software, setSoftware] = useState<SoftwarePackage[]>([]);
  const [swFilter, setSwFilter] = useState("");
  const [pkgToInstall, setPkgToInstall] = useState("");

  const [focusPkg, setFocusPkg] = useState("com.instagram.android");
  const [focusLimit, setFocusLimit] = useState(30);
  const [focusResult, setFocusResult] = useState<any>(null);

  const [repairProblem, setRepairProblem] = useState("I2C HID Device error 10");
  const [repairCategory, setRepairCategory] = useState("touchpad");
  const [repairReport, setRepairReport] = useState<any>(null);

  const [askInput, setAskInput] = useState("");
  const [askOutput, setAskOutput] = useState<any>(null);
  const [audit, setAudit] = useState<AuditEntry[]>([]);

  const [showEnroll, setShowEnroll] = useState(false);
  const [enrollPlatform, setEnrollPlatform] = useState("android");
  const [enrollMethod, setEnrollMethod] = useState("adb_wireless");
  const [enrollId, setEnrollId] = useState("");
  const [enrollName, setEnrollName] = useState("");
  const [enrollHost, setEnrollHost] = useState("");
  const [enrollPort, setEnrollPort] = useState("");
  const [enrollUsername, setEnrollUsername] = useState("");
  const [enrollSerial, setEnrollSerial] = useState("");
  const [guideSteps, setGuideSteps] = useState<string[]>([]);

  const selected = useMemo(
    () => devices.find((d) => d.id === selectedId) ?? devices[0] ?? null,
    [devices, selectedId]
  );

  function notify(msg: string) {
    setToast(msg);
    window.setTimeout(() => setToast(null), 3500);
  }

  async function api<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
    });
    const data = await res.json();
    if (!res.ok) {
      const msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      throw new Error(msg || "Request failed");
    }
    return data as T;
  }

  async function refreshAll() {
    try {
      const [h, devs, logs, wd] = await Promise.all([
        api<{ operating_mode: "diagnostic" | "assisted" | "autonomous" }>("/api/health"),
        api<Device[]>("/api/devices"),
        api<AuditEntry[]>("/api/audit?limit=25"),
        api<{ running: boolean; last_report: any }>("/api/watchdog/status"),
      ]);
      setMode(h.operating_mode);
      setDevices(devs);
      setAudit(logs);
      setWatchdogRunning(wd.running);
      setWatchdogReport(wd.last_report);
      if (!selectedId && devs.length > 0) {
        setSelectedId(devs[0].id);
      }
    } catch (e: any) {
      notify(e.message || "Backend unreachable on :8000");
    }
  }

  useEffect(() => {
    refreshAll();
    const ws = new WebSocket(WS_URL);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "watchdog_report") {
          setWatchdogReport(msg.payload);
          refreshAll();
        }
      } catch {}
    };
    return () => ws.close();
  }, []);

  useEffect(() => {
    if (!showEnroll) return;
    api<{ steps: string[] }>(`/api/devices/guides/${enrollPlatform}`)
      .then((d) => setGuideSteps(d.steps))
      .catch(() => setGuideSteps([]));
    const defaults: Record<string, string> = {
      android: "adb_wireless",
      windows: "local",
      linux: "ssh",
      macos: "ssh",
      mock: "mock",
    };
    setEnrollMethod(defaults[enrollPlatform] || "ssh");
  }, [showEnroll, enrollPlatform]);

  useEffect(() => {
    setFindings([]);
    setInventory(null);
    setSoftware([]);
    setFocusResult(null);
    setRepairReport(null);
  }, [selected?.id]);

  async function switchMode(next: "diagnostic" | "assisted" | "autonomous") {
    setBusy(true);
    try {
      await api("/api/security/mode", {
        method: "POST",
        body: JSON.stringify({ mode: next }),
      });
      setMode(next);
      notify(`Mode set to ${next}`);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeviceAction(action: "connect" | "disconnect" | "revoke") {
    if (!selected) return;
    setBusy(true);
    try {
      await api(`/api/devices/${selected.id}/${action}`, { method: "POST" });
      await refreshAll();
      notify(`Device ${selected.id}: ${action} complete`);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function runDiagnostics() {
    if (!selected) return;
    setBusy(true);
    try {
      const res = await api<Finding[]>(`/api/devices/${selected.id}/diagnostics`);
      setFindings(res);
      notify(`Diagnostics complete (${res.length} finding${res.length === 1 ? "" : "s"})`);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function loadInventory() {
    if (!selected) return;
    setBusy(true);
    try {
      const res = await api<{ hardware: any[]; drivers: any[] }>(`/api/devices/${selected.id}/inventory`);
      setInventory(res);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function loadSoftware() {
    if (!selected) return;
    setBusy(true);
    try {
      const res = await api<SoftwarePackage[]>(`/api/devices/${selected.id}/software`);
      setSoftware(res);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function installPackage() {
    if (!selected || !pkgToInstall.trim()) return;
    setBusy(true);
    try {
      const res = await api<any>(`/api/devices/${selected.id}/software/install`, {
        method: "POST",
        body: JSON.stringify({ package: pkgToInstall.trim(), approved: mode === "autonomous" }),
      });
      notify(`${res.status}: ${res.summary || res.error || pkgToInstall}`);
      setPkgToInstall("");
      await Promise.all([loadSoftware(), refreshAll()]);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleFocus(action: "enforce" | "unlock") {
    if (!selected) return;
    setBusy(true);
    try {
      const res = await api<any>(`/api/devices/${selected.id}/focus/${action}`, {
        method: "POST",
        body: JSON.stringify({ package: focusPkg, limit_minutes: focusLimit }),
      });
      setFocusResult(res);
      await refreshAll();
      notify(res.message || `Updated ${focusPkg}`);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRepairDiagnose() {
    if (!selected) return;
    setBusy(true);
    try {
      const res = await api<any>(`/api/devices/${selected.id}/repair/diagnose`, {
        method: "POST",
        body: JSON.stringify({ problem: repairProblem, category: repairCategory }),
      });
      setRepairReport(res);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAsk(approved: boolean) {
    if (!askInput.trim()) return;
    setBusy(true);
    try {
      const res = await api<any>("/api/ask", {
        method: "POST",
        body: JSON.stringify({ request: askInput.trim(), approved }),
      });
      setAskOutput(res);
      await refreshAll();
      notify(`Executed: ${res.intent}`);
    } catch (e: any) {
      notify(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function submitEnroll(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await api("/api/devices/enroll?approve=true&test_connection=true", {
        method: "POST",
        body: JSON.stringify({
          id: enrollId.trim(),
          name: enrollName.trim() || enrollId.trim(),
          platform: enrollPlatform,
          connection_method: enrollMethod,
          host: enrollHost.trim() || null,
          port: enrollPort ? Number(enrollPort) : null,
          username: enrollUsername.trim() || null,
          serial: enrollSerial.trim() || null,
        }),
      });
      setShowEnroll(false);
      setSelectedId(enrollId.trim());
      setEnrollId("");
      setEnrollName("");
      await refreshAll();
      notify("Device enrolled and verified");
    } catch (err: any) {
      notify(err.message);
    } finally {
      setBusy(false);
    }
  }

  const filteredSoftware = software.filter(
    (s) =>
      s.name.toLowerCase().includes(swFilter.toLowerCase()) ||
      s.package_id.toLowerCase().includes(swFilter.toLowerCase())
  );

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <span className="brand-title">UADA</span>
            <span className="brand-sub">Universal Device Manager</span>
          </div>
          <div className="topbar-actions">
            <button
              className="btn"
              onClick={async () => {
                const res = await api<{ running: boolean }>(`/api/watchdog/toggle?enable=${!watchdogRunning}`, { method: "POST" });
                setWatchdogRunning(res.running);
                notify(res.running ? "Watchdog started" : "Watchdog stopped");
              }}
              disabled={busy}
            >
              <span className={`dot ${watchdogRunning ? "online" : ""}`} style={{ display: "inline-block", marginRight: 6 }} />
              Watchdog {watchdogRunning ? "On" : "Off"}
            </button>
            <div className="segmented" role="group" aria-label="Operating Mode">
              {(["diagnostic", "assisted", "autonomous"] as const).map((m) => (
                <button
                  key={m}
                  className={mode === m ? "active" : ""}
                  onClick={() => switchMode(m)}
                  disabled={busy}
                >
                  {m.charAt(0).toUpperCase() + m.slice(1)}
                </button>
              ))}
            </div>
            <button className="btn btn-primary" onClick={() => setShowEnroll(true)}>
              + Enroll Device
            </button>
          </div>
        </div>
      </header>

      <main className="container">
        <section className="hero-header">
          <h1>Devices</h1>
          <p>Select a device to inspect health, manage software, enforce focus limits, or run verified repairs.</p>
        </section>

        <section className="device-strip">
          {devices.map((d) => (
            <button
              key={d.id}
              className={`device-card ${selected?.id === d.id ? "selected" : ""}`}
              onClick={() => setSelectedId(d.id)}
            >
              <div className="device-card-top">
                <span className="platform-pill">{d.platform}</span>
                <span className="status-pill">
                  <span className={`dot ${d.revoked ? "revoked" : d.status}`} />
                  {d.revoked ? "revoked" : d.status}
                </span>
              </div>
              <div className="device-name">{d.name}</div>
              <div className="device-meta">
                {d.id} &middot; {d.host || d.serial || d.connection_method}
              </div>
            </button>
          ))}
        </section>

        {selected && (
          <section className="workspace">
            <div className="workspace-header">
              <div>
                <h2 className="workspace-title">{selected.name}</h2>
                <div className="workspace-sub">
                  {selected.id} &middot; {selected.platform.toUpperCase()} &middot; {selected.connection_method}
                </div>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button className="btn" onClick={() => handleDeviceAction("connect")} disabled={busy}>
                  Refresh Connection
                </button>
                <button className="btn" onClick={() => handleDeviceAction("disconnect")} disabled={busy}>
                  Disconnect
                </button>
                <button className="btn btn-danger" onClick={() => handleDeviceAction("revoke")} disabled={busy}>
                  Revoke
                </button>
              </div>
            </div>

            <div className="workspace-tabs">
              <button className={`tab-btn ${tab === "overview" ? "active" : ""}`} onClick={() => setTab("overview")}>
                Overview &amp; Diagnostics
              </button>
              <button className={`tab-btn ${tab === "software" ? "active" : ""}`} onClick={() => { setTab("software"); if (software.length === 0) loadSoftware(); }}>
                Software &amp; Updates
              </button>
              <button className={`tab-btn ${tab === "focus" ? "active" : ""}`} onClick={() => setTab("focus")}>
                {selected.platform === "android" ? "Focus & Screen Time" : "Driver & Hardware Repair"}
              </button>
              <button className={`tab-btn ${tab === "ai" ? "active" : ""}`} onClick={() => setTab("ai")}>
                AI Command &amp; Audit
              </button>
            </div>

            <div className="workspace-body">
              {tab === "overview" && (
                <>
                  <div className="grid-2" style={{ marginBottom: 20 }}>
                    <div className="panel">
                      <h3>System Profile</h3>
                      <div className="spec-row"><span className="spec-label">Hostname / Model</span><span>{selected.system_info?.hostname || "-"}</span></div>
                      <div className="spec-row"><span className="spec-label">Operating System</span><span>{selected.system_info ? `${selected.system_info.os_name} ${selected.system_info.os_version}` : "-"}</span></div>
                      <div className="spec-row"><span className="spec-label">Architecture</span><span>{selected.system_info?.architecture || "-"}</span></div>
                      <div className="spec-row"><span className="spec-label">Target Address</span><span>{selected.host ? `${selected.host}:${selected.port || ""}` : selected.serial || "local"}</span></div>
                    </div>
                    <div className="panel">
                      <h3>Live Inspection</h3>
                      <p style={{ fontSize: 13, color: "var(--ink-secondary)", marginTop: 0 }}>
                        Run non-destructive health checks or pull hardware and driver inventory directly from {selected.id}.
                      </p>
                      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                        <button className="btn btn-primary" onClick={runDiagnostics} disabled={busy}>
                          Run Diagnostics
                        </button>
                        <button className="btn" onClick={loadInventory} disabled={busy}>
                          Inspect Hardware &amp; Drivers
                        </button>
                      </div>
                    </div>
                  </div>

                  {findings.map((f, idx) => (
                    <div className="finding" key={idx}>
                      <div className="finding-head">
                        <span>{f.finding}</span>
                        <span className={`badge badge-${f.severity === "high" || f.severity === "critical" ? "high" : f.severity === "medium" ? "medium" : "info"}`}>
                          {f.severity}
                        </span>
                      </div>
                      <div style={{ fontSize: 12.5, color: "var(--ink-secondary)" }}>
                        Category: {f.category}
                        {f.probable_cause ? ` · Cause: ${f.probable_cause}` : ""}
                        {f.recommended_action ? ` · Action: ${f.recommended_action}` : ""}
                      </div>
                    </div>
                  ))}

                  {inventory && (
                    <div className="panel" style={{ marginTop: 16 }}>
                      <h3>Hardware ({inventory.hardware.length}) &amp; Drivers ({inventory.drivers.length})</h3>
                      <div style={{ maxHeight: 240, overflowY: "auto" }}>
                        {inventory.hardware.slice(0, 25).map((h, i) => (
                          <div className="spec-row" key={i}>
                            <span>{h.name}</span>
                            <span className="spec-label">{h.device_class} &middot; {h.status}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}

              {tab === "software" && (
                <>
                  <div className="input-row">
                    <input
                      className="input"
                      placeholder="Filter installed packages..."
                      value={swFilter}
                      onChange={(e) => setSwFilter(e.target.value)}
                    />
                    <input
                      className="input"
                      placeholder="Package name or APK path to install..."
                      value={pkgToInstall}
                      onChange={(e) => setPkgToInstall(e.target.value)}
                    />
                    <button className="btn btn-primary" onClick={installPackage} disabled={busy || !pkgToInstall.trim()}>
                      Install
                    </button>
                    <button className="btn" onClick={loadSoftware} disabled={busy}>
                      Refresh List
                    </button>
                  </div>
                  <div style={{ maxHeight: 360, overflowY: "auto" }}>
                    <table className="table">
                      <thead>
                        <tr><th>Name</th><th>Package ID</th><th>Version</th><th>Source</th></tr>
                      </thead>
                      <tbody>
                        {filteredSoftware.slice(0, 60).map((s, i) => (
                          <tr key={i}>
                            <td>{s.name}</td>
                            <td>{s.package_id}</td>
                            <td>{s.version}</td>
                            <td>{s.source}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}

              {tab === "focus" && selected.platform === "android" && (
                <div className="panel">
                  <h3>Android Screen-Time Guard</h3>
                  <p style={{ fontSize: 13, color: "var(--ink-secondary)", marginTop: 0 }}>
                    Enforces daily app usage thresholds using Android&apos;s package suspension (`pm suspend`), keeping account data intact while preventing launches from the phone.
                  </p>
                  <div className="input-row">
                    <input className="input" value={focusPkg} onChange={(e) => setFocusPkg(e.target.value)} placeholder="Package ID" />
                    <input className="input" type="number" value={focusLimit} onChange={(e) => setFocusLimit(Number(e.target.value))} style={{ maxWidth: 140 }} />
                    <button className="btn btn-primary" onClick={() => handleFocus("enforce")} disabled={busy}>
                      Check &amp; Enforce Limit
                    </button>
                    <button className="btn" onClick={() => handleFocus("unlock")} disabled={busy}>
                      Unlock App
                    </button>
                  </div>
                  {focusResult && <pre className="code-box">{JSON.stringify(focusResult, null, 2)}</pre>}
                </div>
              )}

              {tab === "focus" && selected.platform !== "android" && (
                <div className="panel">
                  <h3>Hardware &amp; Driver Troubleshooter</h3>
                  <div className="input-row">
                    <input className="input" value={repairProblem} onChange={(e) => setRepairProblem(e.target.value)} placeholder="Describe symptom..." />
                    <input className="input" value={repairCategory} onChange={(e) => setRepairCategory(e.target.value)} placeholder="Category (touchpad, wifi, bluetooth)" style={{ maxWidth: 220 }} />
                    <button className="btn btn-primary" onClick={handleRepairDiagnose} disabled={busy}>
                      Diagnose Hypotheses
                    </button>
                  </div>
                  {repairReport && <pre className="code-box">{JSON.stringify(repairReport, null, 2)}</pre>}
                </div>
              )}

              {tab === "ai" && (
                <>
                  <div className="input-row">
                    <input
                      className="input"
                      value={askInput}
                      onChange={(e) => setAskInput(e.target.value)}
                      placeholder={`e.g. Diagnose battery on ${selected.id}`}
                    />
                    <button className="btn" onClick={() => handleAsk(false)} disabled={busy}>
                      Plan / Read-Only
                    </button>
                    <button className="btn btn-primary" onClick={() => handleAsk(true)} disabled={busy}>
                      Execute
                    </button>
                  </div>
                  {askOutput && <pre className="code-box">{JSON.stringify(askOutput, null, 2)}</pre>}

                  {watchdogReport && (
                    <div className="panel" style={{ marginTop: 18 }}>
                      <h3>Latest Watchdog Sweep ({watchdogReport.devices_checked} devices)</h3>
                      <pre className="code-box">{JSON.stringify(watchdogReport, null, 2)}</pre>
                    </div>
                  )}

                  <h3 style={{ marginTop: 24, marginBottom: 10, fontSize: 15 }}>Recent Audit Log</h3>
                  <table className="table">
                    <thead>
                      <tr><th>Task</th><th>Device</th><th>Action</th><th>Approval</th><th>Result</th></tr>
                    </thead>
                    <tbody>
                      {audit.map((a) => (
                        <tr key={a.task_id}>
                          <td>{a.task_id}</td>
                          <td>{a.target_device}</td>
                          <td>{a.actual_action}</td>
                          <td>{a.approval_status}</td>
                          <td>{a.result}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )}
            </div>
          </section>
        )}
      </main>

      {showEnroll && (
        <div className="modal-backdrop" onClick={() => setShowEnroll(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h2>Enroll New Device</h2>
            <p style={{ fontSize: 13, color: "var(--ink-secondary)", margin: 0 }}>
              Follow the platform setup steps, then verify and add your device.
            </p>
            <div className="guide-list">
              {guideSteps.map((s, i) => <div key={i}>{s}</div>)}
            </div>
            <form onSubmit={submitEnroll}>
              <div className="input-row">
                <select className="input" value={enrollPlatform} onChange={(e) => setEnrollPlatform(e.target.value)}>
                  <option value="android">Android</option>
                  <option value="windows">Windows</option>
                  <option value="linux">Linux</option>
                  <option value="macos">macOS</option>
                  <option value="mock">Mock</option>
                </select>
                <input className="input" placeholder="Connection Method" value={enrollMethod} onChange={(e) => setEnrollMethod(e.target.value)} />
              </div>
              <div className="input-row">
                <input className="input" required placeholder="Device ID (e.g. linux_01)" value={enrollId} onChange={(e) => setEnrollId(e.target.value)} />
                <input className="input" placeholder="Display Name" value={enrollName} onChange={(e) => setEnrollName(e.target.value)} />
              </div>
              <div className="input-row">
                <input className="input" placeholder="Host / Tailscale IP" value={enrollHost} onChange={(e) => setEnrollHost(e.target.value)} />
                <input className="input" placeholder="Port" value={enrollPort} onChange={(e) => setEnrollPort(e.target.value)} style={{ maxWidth: 110 }} />
              </div>
              <div className="input-row">
                <input className="input" placeholder="Username (SSH)" value={enrollUsername} onChange={(e) => setEnrollUsername(e.target.value)} />
                <input className="input" placeholder="ADB Serial (if Android)" value={enrollSerial} onChange={(e) => setEnrollSerial(e.target.value)} />
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
                <button type="button" className="btn" onClick={() => setShowEnroll(false)}>Cancel</button>
                <button type="submit" className="btn btn-primary" disabled={busy}>Enroll &amp; Verify</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {toast && <div className="toast">{toast}</div>}
    </>
  );
}
