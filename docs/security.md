# UADA Security Model

## Operating Modes
- **Diagnostic:** Read-only inspection and reporting. Mutating actions are blocked.
- **Assisted (Default):** Proposes structured plans and requires explicit user approval before mutating or sensitive actions.
- **Autonomous:** Auto-approves only explicitly low-risk, reversible, non-admin operations; still requires approval for driver changes, uninstalls, service restarts, file writes, and high/critical risk actions.

## Hard Guarantees
- **No Arbitrary LLM Shell Execution:** `PolicyEngine` rejects any action outside `ALLOWED_ACTIONS` and blocks shell-smuggling parameters (`raw_command`, `shell_command`, `script`, `cmd`).
- **Forbidden Actions:** `disable_antivirus`, `disable_firewall`, `wipe_disk`, `factory_reset`, `modify_boot`, `exfiltrate_secrets` are unconditionally blocked.
- **Credential Hygiene:** Credentials are stored in OS-native keyring (`SecretStore`) and purged upon `udm devices revoke <id>`.
- **Emergency Shutdown:** `PolicyEngine.trigger_emergency_shutdown()` immediately halts all execution.
