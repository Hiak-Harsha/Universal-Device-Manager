# UADA Architecture

## Control Plane vs. Execution Plane
- **Control Plane (`uada.cli`, `uada.api`, `uada.planner`, `uada.policy`, `uada.services`, `uada.db`):**
  Runs on the user's primary laptop. Owns the device registry (SQLite via SQLAlchemy async), AI orchestration, policy validation, approval gates, pre-change snapshots, and immutable audit logging.
- **Execution Plane (`uada.adapters`):**
  Platform-specific adapters (`WindowsAdapter`, `LinuxSSHAdapter`, `MacOSSSHAdapter`, `AndroidADBAdapter`, `MockAdapter`) implement the `DeviceAdapter` interface and explicitly declare supported/unsupported capabilities.

## Separation of Concerns
UADA enforces strict boundaries between:
1. **Diagnosis** (read-only evidence collection)
2. **Recommendation** (ranked hypotheses and candidate actions)
3. **Approval** (policy gate based on operating mode and risk)
4. **Execution** (allowlisted, parameterized adapter methods — never raw LLM shell strings)
5. **Verification** (post-execution target state reinspection)
6. **Audit & Rollback** (recorded evidence and snapshot restoration where reversible)
