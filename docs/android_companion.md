# Android Companion Application Architecture (Phase 13)

## Overview
While initial Android management uses USB and Wireless ADB (`AndroidADBAdapter`), remote-network Android administration without exposing ADB ports uses an **authenticated outbound companion app** communicating over HTTPS with the FastAPI control plane (`/api/companion/heartbeat`, `/api/devices/enroll`).

## Security & Platform Boundaries
- **Outbound TLS Only:** The companion initiates outbound HTTPS connections (e.g., over Tailscale) to the laptop control plane; no inbound listening ports on the phone.
- **User-Approved Operations:** Operations use official Android APIs (`PackageInstaller`, `UsageStatsManager`, `BatteryManager`, `WorkManager`) with explicit on-device user consent.
- **Revocation:** Calling `udm devices revoke <id>` invalidates the companion's registration and rejects subsequent heartbeats (`HTTP 403`).
- **No Root Assumptions:** Root-only system modifications are never assumed or bypassed.
