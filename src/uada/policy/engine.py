"""Deterministic policy engine and allowlisted action validator."""

from __future__ import annotations

from uada.core.enums import OperatingMode, OperationType, RiskLevel
from uada.core.exceptions import (
    ApprovalRequiredError,
    DeviceRevokedError,
    PolicyViolationError,
    UnsupportedCapabilityError,
)
from uada.core.models import DeviceCapabilities, DeviceRecord, PlannedAction

ALLOWED_ACTIONS: set[str] = {
    "install_software",
    "uninstall_software",
    "update_software",
    "run_diagnostics",
    "repair_driver",
    "system_file_repair",
    "restart_service",
    "write_file",
    "capture_screenshot",
    "suspend_package",
    "unsuspend_package",
}

READ_ONLY_ACTIONS: set[str] = {"run_diagnostics", "capture_screenshot"}

FORBIDDEN_ACTIONS: set[str] = {
    "run_shell",
    "exec_shell",
    "raw_command",
    "disable_antivirus",
    "disable_defender",
    "disable_firewall",
    "wipe_disk",
    "factory_reset",
    "modify_boot",
    "exfiltrate_secrets",
}

ALWAYS_APPROVAL_REQUIRED_ACTIONS: set[str] = {
    "repair_driver",
    "system_file_repair",
    "uninstall_software",
    "restart_service",
    "write_file",
}


class PolicyEngine:
    """Independently validates every PlannedAction before execution."""

    def __init__(self, mode: OperatingMode = OperatingMode.ASSISTED) -> None:
        self.mode = mode
        self.emergency_shutdown = False

    def trigger_emergency_shutdown(self) -> None:
        self.emergency_shutdown = True

    def clear_emergency_shutdown(self) -> None:
        self.emergency_shutdown = False

    def validate(
        self,
        action: PlannedAction,
        device: DeviceRecord,
        *,
        capabilities: DeviceCapabilities | None = None,
        approved: bool = False,
    ) -> None:
        if self.emergency_shutdown:
            raise PolicyViolationError("Emergency shutdown is active; all execution is blocked.")

        if device.revoked:
            raise DeviceRevokedError(f"Target device '{device.id}' is revoked.")

        if not device.approved:
            raise PolicyViolationError(f"Target device '{device.id}' is not approved for management.")

        if action.action in FORBIDDEN_ACTIONS:
            raise PolicyViolationError(f"Action '{action.action}' is strictly forbidden by security policy.")

        if action.action not in ALLOWED_ACTIONS:
            raise PolicyViolationError(
                f"Action '{action.action}' is not in the allowlisted action set."
            )

        # Reject raw shell command parameters if an LLM tries to smuggle them
        for bad_key in ("raw_command", "shell_command", "script", "cmd"):
            if bad_key in action.parameters:
                raise PolicyViolationError(
                    f"Arbitrary shell parameter '{bad_key}' is forbidden."
                )

        if capabilities is not None and not capabilities.supports(action.action):
            raise UnsupportedCapabilityError(
                f"Device '{device.id}' does not support capability '{action.action}'."
            )

        is_read_only = (
            action.action in READ_ONLY_ACTIONS
            and action.operation_type == OperationType.DIAGNOSIS
        )

        if self.mode == OperatingMode.DIAGNOSTIC and not is_read_only:
            raise PolicyViolationError(
                f"Diagnostic mode is read-only; action '{action.action}' is blocked."
            )

        if is_read_only:
            return

        needs_approval = (
            action.approval_required
            or action.action in ALWAYS_APPROVAL_REQUIRED_ACTIONS
            or action.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}
            or action.requires_admin
            or not action.reversible
        )

        if self.mode == OperatingMode.AUTONOMOUS:
            # Autonomous mode auto-approves pre-authorized maintenance (install/update/diagnostics)
            # on approved devices, while still requiring explicit approval for destructive or
            # driver/system-file changes and blocking all forbidden actions.
            if (
                action.risk_level in {RiskLevel.LOW, RiskLevel.MEDIUM}
                and action.action not in ALWAYS_APPROVAL_REQUIRED_ACTIONS
            ):
                needs_approval = False

        if needs_approval and not approved:
            raise ApprovalRequiredError(
                f"Action '{action.action}' on '{device.id}' requires explicit user approval."
            )
