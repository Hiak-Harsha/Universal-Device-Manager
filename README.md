# Universal AI Device Administrator (UADA)

A centralized, policy-controlled, AI-assisted multi-device management, diagnostics, repair, and configuration orchestration platform for **Windows**, **Linux**, **macOS**, and **Android**.

---

## Architecture Overview

UADA strictly separates the **Control Plane** (planning, policy, approval, state, audit) from the **Execution Plane** (platform adapters):

- **Control Plane (`src/uada/`):**
  - `cli/app.py`: Typer + Rich terminal interface (`udm`) with human-readable and `--json` output.
  - `api/app.py`: FastAPI REST & WebSocket (`/ws/events`) backend serving the Apple-style React UI, device/focus/repair endpoints, watchdog controls, and companion heartbeat.
  - `planner/llm.py`: Provider-independent AI planner (`create_planner()` supporting local **Ollama** `llama3.2:latest`, OpenAI-compatible APIs, and `DeterministicRulePlanner` offline fallback) emitting strictly typed Pydantic `PlannedAction` objects—**never** raw shell commands.
  - `policy/engine.py`: `PolicyEngine` enforcing `Diagnostic`, `Assisted`, and `Autonomous` operating modes, action allowlists, forbidden-action blocks, shell-parameter rejection, and emergency shutdown.
  - `db/`: Async SQLAlchemy + SQLite persistence (`devices`, `audit_logs`, `snapshots`, `repair_history`).
  - `core/secrets.py`: `SecretStore` backed by OS-native `keyring` (purged automatically on device revocation).
- **Execution Plane (`src/uada/adapters/`):**
  - `base.py`: Unified `DeviceAdapter` interface with explicit `discover_capabilities()`.
  - `windows.py`: `WindowsAdapter` (local & remote SSH+PowerShell, WinGet, PnPUtil, CIM/WMI, Event Logs, DISM/SFC).
  - `linux_ssh.py`: `LinuxSSHAdapter` (`asyncssh` + SFTP, APT/DNF, `systemd`, `journalctl`, `lsblk`, `lspci`).
  - `macos_ssh.py`: `MacOSSSHAdapter` (`asyncssh`, Homebrew, `system_profiler`, `launchctl`, respecting SIP/TCC).
  - `android_adb.py`: `AndroidADBAdapter` (USB & Wireless ADB, `pm`, `dumpsys`, `logcat`, `screencap`, `suspend_package`).
  - `mock.py`: `MockAdapter` with configurable failure modes (`MockBehavior`) for deterministic testing.
- **Core Services (`src/uada/services/`):**
  - `enrollment.py`: Guided enrollment workflow, platform setup guides, prerequisite detection, and revocation.
  - `software.py`: Trusted-source allowlisted software resolution, install, update, comparison, and verification.
  - `diagnostics.py`: Structured `DiagnosticFinding` and `HealthReport` engine.
  - `driver_repair.py`: Multi-hypothesis driver/hardware diagnosis, pre-change snapshot gate, replacement policy guards, and physical-fault boundary reporting.
  - `config_sync.py`: YAML desired-state manifests, per-device overrides, diff & conflict detection, and snapshot-based rollback.
  - `screen_time.py`: Android **Screen-Time Guard** (`udm focus enforce` / `unlock`) using `dumpsys usagestats` and `pm suspend`.
  - `watchdog.py`: Autonomous background watchdog (`WatchdogService`) running periodic health diagnostics and Screen-Time Guard checks with live WebSocket alerts.
- **Web Dashboard (`frontend/`) & Android Companion (`android_companion/`):**
  - Apple-style React + TypeScript + Vite Control Center (`frontend/src/App.tsx`, `frontend/src/styles.css`) served both via Vite and directly from FastAPI over Tailscale (`http://100.122.197.85:8000`).
  - Native Android Companion APK (`android_companion/`) with an adaptive launcher icon, isolated `:wallpaper` process (`UadaLiveWallpaperService` dual lock/home video playback), live battery/storage telemetry, Screen-Time Guard status, outbound Tailscale heartbeat, and **Remote Device & AI Control** (`POST /api/ask`, `GET /api/devices`).

---

## Quick Start

### 1. Backend & CLI Setup
```powershell
cd C:\Users\madha\Workspace\03_Development_Projects\uada
python -m venv .venv
.\.venv\Scripts\activate
pip install -e ".[dev]"
```

### 2. Common CLI Commands
```powershell
udm status
udm security status
udm security mode autonomous   # or assisted / diagnostic

udm devices list
udm devices enroll
udm devices inspect <id>
udm devices revoke <id>

udm diagnostics run <id>
udm diagnostics hardware <id>
udm diagnostics drivers <id>

udm software list <id>
udm software install <id> <package>
udm software compare <id_a> <id_b>

udm repair diagnose <id> "<symptom>" --category touchpad
udm config diff <id> <manifest.yaml>
udm config rollback <snapshot_id>

udm focus enforce <android_id> --package com.instagram.android --limit 30
udm focus unlock <android_id> --package com.instagram.android

udm ask "Diagnose battery on <id>"
udm history
```

### 3. Web Dashboard
Start the FastAPI backend and Vite frontend:
```powershell
.\.venv\Scripts\uvicorn.exe uada.api.app:app --host 127.0.0.1 --port 8000
```
```powershell
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` (or the port printed by Vite, e.g., `5174` if `5173` is in use).

---

## Security & Platform Boundaries
- **No Arbitrary LLM Shell Execution:** Every action is validated against `ALLOWED_ACTIONS` and Pydantic schemas before execution.
- **Destructive Action Safeguards:** `wipe_disk`, `disable_antivirus`, `disable_firewall`, `factory_reset`, `modify_boot`, and `exfiltrate_secrets` are unconditionally blocked.
- **Respects OS Security Models:** Never bypasses Windows UAC, macOS SIP/TCC, or Android `SET_WALLPAPER_COMPONENT` / scoped storage protections.

---

## Verification & Test Results

### Automated Test Suite (`pytest tests/ -v`)
- **Total:** **42 passed, 0 failed**
  - **Unit Tests (`tests/unit/`):**
    - `test_phase1_foundation.py` (4 passed): SQLite repository CRUD, enrollment/connect/revoke + credential purge, `SecretStore` non-leakage, CLI `--json` smoke checks.
    - `test_phase5_software.py` (3 passed): Package resolution, untrusted source/URL blocking, post-install verification failure auditing.
    - `test_phase6_diagnostics.py` (1 passed): `DiagnosticsService` & `HealthReport`, revoked device blocking.
    - `test_phase7_drivers.py` (3 passed): Multi-hypothesis diagnosis, approval/backup gates, physical-fault notice, driver downgrade/unsigned policy guards.
    - `test_phase8_config_sync.py` (1 passed): YAML manifest parsing, overrides, conflict detection, snapshot apply, and rollback.
    - `test_phase9_planner_policy.py` (4 passed): `AIOrchestrator` lifecycle, Diagnostic/Assisted/Autonomous mode rules, malicious LLM action & emergency shutdown blocking, `create_planner()` Ollama/deterministic selection.
    - `test_screen_time.py` (2 passed): Android `usagestats` duration parsing and `pm suspend` / `unsuspend` enforcement.
    - `test_watchdog.py` (1 passed): `WatchdogService` periodic sweep across online and offline devices.
  - **Adapter Tests (`tests/adapters/`):**
    - `test_linux_ssh_adapter.py` (3 passed): SSH connect, OS/capability discovery, APT install+verify, shell-injection token rejection, offline/auth failures.
    - `test_windows_adapter.py` (2 passed): Mocked PowerShell install/verify/diagnostics/elevation guard + live read-only local Windows 11 smoke check.
    - `test_android_adb_adapter.py` (2 passed): USB/wireless ADB connect, device info, APK install, uninstall verification, diagnostics, unauthorized error handling.
  - **Integration Tests (`tests/integration/`):**
    - `test_15_scenarios.py` (15 passed): All 15 required failure, security, disconnect, reboot, backup, rollback, and unauthorized-target scenarios.
    - `test_api.py` (1 passed): FastAPI lifecycle, enrollment, diagnostics, `/api/ask` approval gate (`409` -> `200`), and audit log endpoint.

### Frontend Build & Live Device Verification
- **React + TypeScript Build (`frontend/`):** `npm run build` (`tsc && vite build`) passed cleanly (`31 modules transformed`, `dist/` built in `869ms`).
- **Live Host (`win_local` — Windows 11):** Enrolled locally, verified system info/hardware/drivers, pinpointed `I2C HID Device` (`ACPI\COMP0001\1`, `ProblemCode: 10`), and verified `udm ask` with local Ollama (`llama3.2:latest`).
- **Live Android (`android_01` — Nothing `A059`, Android 17 via Tailscale `100.75.22.32:35629` & LAN ADB):** Enrolled, verified `diagnostics` (battery health & storage), built/installed signed `android_companion` APK (`:wallpaper` isolated process), verified live `udm focus enforce` (`com.instagram.android` suspended at `45.62m >= 30m`), and verified two-way Tailscale control (`100.122.197.85:8000`).

---

## License

MIT License — see [LICENSE](LICENSE) for details.
