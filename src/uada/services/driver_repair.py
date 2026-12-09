"""Driver and hardware troubleshooting & repair engine (separate diagnosis vs. repair vs. verification)."""

from __future__ import annotations

import hashlib
import json
import uuid

from pydantic import BaseModel, Field

from uada.adapters.factory import AdapterFactory
from uada.core.enums import (
    ApprovalStatus,
    ConfidenceLevel,
    OperationType,
    RiskLevel,
)
from uada.core.exceptions import (
    ApprovalRequiredError,
    BackupError,
    DeviceRevokedError,
    PolicyViolationError,
)
from uada.core.models import (
    ActionResult,
    AuditRecord,
    DriverInfo,
    HardwareDevice,
    PlannedAction,
    SnapshotRecord,
)
from uada.db.repository import (
    AuditRepository,
    DeviceRepository,
    RepairHistoryRepository,
    SnapshotRepository,
)

TRUSTED_DRIVER_SOURCES = ("oem", "laptop_manufacturer", "hardware_vendor", "os_update")


class RootCauseHypothesis(BaseModel):
    hypothesis: str
    evidence: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel
    appears_physical: bool = False


class RepairCandidate(BaseModel):
    rank: int
    title: str
    action: PlannedAction
    expected_effect: str
    risk_level: RiskLevel
    requires_reboot: bool = False


class HardwareDiagnosisReport(BaseModel):
    repair_id: str
    device_id: str
    problem: str
    matched_hardware: list[HardwareDevice] = Field(default_factory=list)
    matched_drivers: list[DriverInfo] = Field(default_factory=list)
    hypotheses: list[RootCauseHypothesis] = Field(default_factory=list)
    repair_candidates: list[RepairCandidate] = Field(default_factory=list)
    physical_fault_suspected: bool = False
    physical_fault_notice: str | None = None


class DriverRepairService:
    """Separates hardware/driver diagnosis, backup, approved repair, and reinspection."""

    def __init__(
        self,
        device_repo: DeviceRepository,
        audit_repo: AuditRepository,
        snapshot_repo: SnapshotRepository,
        repair_repo: RepairHistoryRepository,
        factory: AdapterFactory,
    ) -> None:
        self._devices = device_repo
        self._audit = audit_repo
        self._snapshots = snapshot_repo
        self._repairs = repair_repo
        self._factory = factory

    @staticmethod
    def validate_driver_replacement(
        current: DriverInfo | None,
        candidate_version: str,
        candidate_signed: bool,
        candidate_source: str,
    ) -> None:
        if candidate_source not in TRUSTED_DRIVER_SOURCES:
            raise PolicyViolationError(
                f"Untrusted driver source '{candidate_source}'. Allowed: {TRUSTED_DRIVER_SOURCES}"
            )
        if not candidate_signed:
            raise PolicyViolationError("Refusing to install an unsigned driver.")
        if current and current.status == "OK" and current.version and candidate_version < current.version:
            raise PolicyViolationError(
                f"Refusing to downgrade working driver ({current.version} -> {candidate_version})."
            )

    async def diagnose(
        self,
        device_id: str,
        problem: str,
        category: str = "touchpad",
    ) -> HardwareDiagnosisReport:
        dev = await self._devices.get(device_id)
        if dev.revoked:
            raise DeviceRevokedError(f"Device '{device_id}' is revoked.")

        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            hw = await adapter.get_hardware_inventory()
            drivers = await adapter.get_driver_inventory()
            logs = await adapter.get_logs(limit=25)
        finally:
            await adapter.disconnect()

        keyword = category.lower()
        matched_hw = [
            h
            for h in hw
            if keyword in h.name.lower()
            or keyword in h.device_class.lower()
            or (h.status == "Error")
        ]
        matched_drv = [d for d in drivers if keyword in d.device_name.lower() or d.status == "Error"]

        hypotheses: list[RootCauseHypothesis] = []
        candidates: list[RepairCandidate] = []
        physical = False
        physical_notice = None

        error_hw = [h for h in matched_hw if h.status == "Error"]
        if error_hw:
            hypotheses.append(
                RootCauseHypothesis(
                    hypothesis="Device driver failed to start or PnP state is degraded.",
                    evidence=[f"{h.name}: status={h.status}, code={h.error_code}" for h in error_hw],
                    confidence=ConfidenceLevel.HIGH,
                )
            )
            candidates.append(
                RepairCandidate(
                    rank=1,
                    title="Rescan PnP devices and reinitialize driver",
                    action=PlannedAction(
                        action="repair_driver",
                        target=device_id,
                        operation_type=OperationType.REPAIR,
                        parameters={"category": category, "hardware_id": error_hw[0].hardware_id or ""},
                        requires_admin=True,
                        risk_level=RiskLevel.MEDIUM,
                        approval_required=True,
                    ),
                    expected_effect="Re-enumerates device and restarts driver stack.",
                    risk_level=RiskLevel.MEDIUM,
                    requires_reboot=False,
                )
            )
        elif not matched_hw and ("not detected" in problem.lower() or "physical" in problem.lower()):
            physical = True
            physical_notice = (
                "Target hardware was not detected in OS enumeration. Remote software repair "
                "cannot diagnose or fix a physical disconnection, ribbon cable fault, or hardware failure."
            )
            hypotheses.append(
                RootCauseHypothesis(
                    hypothesis="Possible physical hardware disconnection or BIOS/UEFI disablement.",
                    evidence=["No matching device found in PnP/hardware inventory."],
                    confidence=ConfidenceLevel.MEDIUM,
                    appears_physical=True,
                )
            )
        else:
            hypotheses.append(
                RootCauseHypothesis(
                    hypothesis="Driver appears healthy in OS inventory; issue may be power-management or input-daemon state.",
                    evidence=[f"Matched hardware: {[h.name for h in matched_hw]}", f"Recent logs checked: {len(logs)}"],
                    confidence=ConfidenceLevel.MEDIUM,
                )
            )
            hypotheses.append(
                RootCauseHypothesis(
                    hypothesis="Intermittent hardware/firmware fault (cannot be confirmed remotely).",
                    evidence=["Software driver status reports OK."],
                    confidence=ConfidenceLevel.LOW,
                    appears_physical=True,
                )
            )
            candidates.append(
                RepairCandidate(
                    rank=1,
                    title="Rescan PnP bus and verify device state",
                    action=PlannedAction(
                        action="repair_driver",
                        target=device_id,
                        operation_type=OperationType.REPAIR,
                        parameters={"category": category},
                        requires_admin=True,
                        risk_level=RiskLevel.MEDIUM,
                        approval_required=True,
                    ),
                    expected_effect="Refreshes device enumeration without replacing driver binaries.",
                    risk_level=RiskLevel.MEDIUM,
                )
            )

        repair_id = f"rep-{uuid.uuid4().hex[:8]}"
        await self._repairs.save_record(
            repair_id=repair_id,
            device_id=device_id,
            problem_description=problem,
            hypotheses=[h.model_dump(mode="json") for h in hypotheses],
            selected_action=None,
            status="diagnosed",
            verified=False,
            unresolved_notes=physical_notice,
        )

        return HardwareDiagnosisReport(
            repair_id=repair_id,
            device_id=device_id,
            problem=problem,
            matched_hardware=matched_hw,
            matched_drivers=matched_drv,
            hypotheses=hypotheses,
            repair_candidates=candidates,
            physical_fault_suspected=physical,
            physical_fault_notice=physical_notice,
        )

    async def apply_repair(
        self,
        repair_id: str,
        candidate: RepairCandidate,
        *,
        approved: bool,
        simulate_backup_failure: bool = False,
    ) -> ActionResult:
        if not approved:
            raise ApprovalRequiredError("Explicit user approval is required before executing driver repair.")

        dev = await self._devices.get(candidate.action.target)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            # Step 10: Capture pre-change driver snapshot
            if simulate_backup_failure:
                raise BackupError("Pre-repair driver snapshot failed; aborting repair for safety.")
            drivers = await adapter.get_driver_inventory()
            snap_payload = {"drivers": [d.model_dump(mode="json") for d in drivers]}
            raw = json.dumps(snap_payload, sort_keys=True)
            snap = SnapshotRecord(
                snapshot_id=f"snap-{uuid.uuid4().hex[:8]}",
                device_id=dev.id,
                task_id=repair_id,
                snapshot_type="driver_inventory",
                payload=snap_payload,
                checksum=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            )
            await self._snapshots.save(snap)

            # Step 12: Execute repair
            res = await adapter.execute_validated_action(candidate.action)
            res.backup_ref = snap.snapshot_id

            # Step 14-15: Reinspect & verify
            ver = await adapter.verify_operation(candidate.action, res)
            res.verification = ver

            await self._repairs.save_record(
                repair_id=repair_id,
                device_id=dev.id,
                problem_description=candidate.title,
                hypotheses=[],
                selected_action=candidate.action.action,
                status="repaired" if ver.verified else "unresolved",
                verified=ver.verified,
                unresolved_notes=None if ver.verified else ver.notes,
            )
            await self._audit.record(
                AuditRecord(
                    task_id=res.task_id,
                    user_request=f"Driver repair {repair_id}",
                    target_device=dev.id,
                    planned_action=candidate.action.model_dump(mode="json"),
                    actual_action=candidate.action.action,
                    approval_status=ApprovalStatus.APPROVED,
                    result=res.status,
                    exit_status=res.exit_code,
                    verification_evidence=ver.model_dump(mode="json"),
                    backup_reference=snap.snapshot_id,
                    rollback_available=res.rollback_available,
                )
            )
            return res
        finally:
            await adapter.disconnect()
