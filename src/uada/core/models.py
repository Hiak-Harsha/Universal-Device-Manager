"""Core Pydantic domain models for UADA."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from uada.core.enums import (
    ActionStatus,
    ApprovalStatus,
    ConfidenceLevel,
    ConnectionMethod,
    DeviceStatus,
    OperationType,
    Platform,
    RiskLevel,
    Severity,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class CapabilityDeclaration(BaseModel):
    """Explicit capability metadata declared by a device adapter."""

    operation: str
    supported: bool
    requires_admin: bool = False
    dependencies: list[str] = Field(default_factory=list)
    restrictions: list[str] = Field(default_factory=list)
    verification_method: str = "state_reinspection"


class DeviceCapabilities(BaseModel):
    """Complete capability matrix for a device."""

    platform: Platform
    capabilities: dict[str, CapabilityDeclaration] = Field(default_factory=dict)
    missing_dependencies: list[str] = Field(default_factory=list)
    discovered_at: datetime = Field(default_factory=utc_now)

    def supports(self, operation: str) -> bool:
        cap = self.capabilities.get(operation)
        return bool(cap and cap.supported)


class SystemInfo(BaseModel):
    """Normalized system information across platforms."""

    hostname: str
    platform: Platform
    os_name: str
    os_version: str
    architecture: str
    kernel_version: str | None = None
    cpu_model: str | None = None
    cpu_cores: int | None = None
    memory_total_mb: int | None = None
    uptime_seconds: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class DeviceRecord(BaseModel):
    """Registered device entity."""

    id: str
    name: str
    platform: Platform
    connection_method: ConnectionMethod
    host: str | None = None
    port: int | None = None
    username: str | None = None
    serial: str | None = None
    status: DeviceStatus = DeviceStatus.PENDING
    approved: bool = False
    revoked: bool = False
    tags: list[str] = Field(default_factory=list)
    system_info: SystemInfo | None = None
    capabilities: DeviceCapabilities | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    last_seen_at: datetime | None = None


class EnrollmentRequest(BaseModel):
    """Input payload for enrolling a new device."""

    id: str
    name: str
    platform: Platform
    connection_method: ConnectionMethod
    host: str | None = None
    port: int | None = None
    username: str | None = None
    serial: str | None = None
    key_path: str | None = None
    tags: list[str] = Field(default_factory=list)


class SoftwarePackage(BaseModel):
    """Installed or available software package."""

    name: str
    package_id: str
    version: str
    available_version: str | None = None
    source: str
    outdated: bool = False


class HardwareDevice(BaseModel):
    """Hardware component inventory entry."""

    name: str
    device_class: str
    manufacturer: str | None = None
    model: str | None = None
    hardware_id: str | None = None
    status: str = "OK"
    error_code: str | None = None
    driver_provider: str | None = None
    driver_version: str | None = None
    driver_date: str | None = None


class DriverInfo(BaseModel):
    """Driver metadata and signature status."""

    device_name: str
    hardware_id: str | None = None
    inf_name: str | None = None
    provider: str | None = None
    version: str | None = None
    date: str | None = None
    signed: bool | None = None
    status: str = "OK"
    error_code: str | None = None


class DiagnosticFinding(BaseModel):
    """Structured diagnostic result — distinguishes finding from root cause."""

    category: str
    finding: str
    evidence: list[str] = Field(default_factory=list)
    severity: Severity = Severity.INFO
    probable_cause: str | None = None
    confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM
    recommended_action: str | None = None
    required_permission: str = "read_only"
    expected_risk: RiskLevel = RiskLevel.LOW
    verification_procedure: str = "Re-run diagnostic check and inspect state."


class PlannedAction(BaseModel):
    """Strictly typed action schema produced by CLI/AI planner and validated before execution."""

    action: str
    target: str
    operation_type: OperationType = OperationType.DIAGNOSIS
    parameters: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    requires_admin: bool = False
    risk_level: RiskLevel = RiskLevel.LOW
    approval_required: bool = True
    reversible: bool = True
    rationale: str = ""
    timeout_seconds: int = 60


class VerificationResult(BaseModel):
    """Evidence-based verification outcome."""

    verified: bool
    method: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""
    checked_at: datetime = Field(default_factory=utc_now)


class ActionResult(BaseModel):
    """Result of executing a validated action."""

    task_id: str
    action: str
    target: str
    status: ActionStatus
    exit_code: int = 0
    summary: str = ""
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    verification: VerificationResult | None = None
    backup_ref: str | None = None
    rollback_available: bool = False
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime = Field(default_factory=utc_now)


class AuditRecord(BaseModel):
    """Immutable audit log entry."""

    task_id: str
    user_request: str
    target_device: str
    planned_action: dict[str, Any]
    actual_action: str
    approval_status: ApprovalStatus
    timestamp: datetime = Field(default_factory=utc_now)
    result: ActionStatus
    exit_status: int | None = None
    verification_evidence: dict[str, Any] = Field(default_factory=dict)
    error_information: str | None = None
    backup_reference: str | None = None
    rollback_available: bool = False


class SnapshotRecord(BaseModel):
    """Pre-change configuration/state snapshot for rollback."""

    snapshot_id: str
    device_id: str
    task_id: str
    snapshot_type: str
    payload: dict[str, Any]
    checksum: str
    created_at: datetime = Field(default_factory=utc_now)
