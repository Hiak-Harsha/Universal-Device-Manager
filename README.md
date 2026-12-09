# Universal AI Device Administrator (UADA)

A centralized, policy-controlled, AI-assisted device management, diagnostics, repair, and configuration orchestration platform for **Windows**, **Linux**, **macOS**, and **Android**.

## Architecture Overview
- **Control Plane:** CLI (`udm`), FastAPI backend, SQLite state & audit store, policy engine, approval workflow, and provider-independent AI planner.
- **Execution Plane:** Modular, capability-aware device adapters (`LinuxSSHAdapter`, `WindowsAdapter`, `MacOSSSHAdapter`, `AndroidADBAdapter`, `MockAdapter`).
- **Safety Guarantees:** The AI planner emits structured, Pydantic-validated actions only—never raw shell commands. All sensitive or destructive operations require explicit approval, pre-change snapshots where supported, and post-execution verification.

## Quick Start
```powershell
.\.venv\Scripts\activate
udm status
udm devices list
udm devices enroll
```
