"""Screen-time guard service for enforcing daily app usage limits on Android."""

from __future__ import annotations

import re
from pydantic import BaseModel

from uada.adapters.android_adb import AndroidADBAdapter
from uada.adapters.factory import AdapterFactory
from uada.core.enums import ActionStatus, ApprovalStatus, OperationType, Platform, RiskLevel
from uada.core.exceptions import UnsupportedCapabilityError
from uada.core.models import AuditRecord, PlannedAction
from uada.db.repository import AuditRepository, DeviceRepository


_TIME_RE = re.compile(r'totalTimeUsed="([^"]+)"|totalTimeVisible="([^"]+)"')
_HMS_RE = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def parse_android_duration_minutes(raw: str) -> float:
    """Parse Android usagestats duration strings like '1h23m45s' or '45:12' or ms."""
    text = raw.strip()
    if text.isdigit():
        return int(text) / 60000.0
    if ":" in text:
        parts = [p for p in text.split(":") if p.isdigit()]
        if len(parts) == 2:
            return int(parts[0]) + int(parts[1]) / 60.0
        if len(parts) == 3:
            return int(parts[0]) * 60 + int(parts[1]) + int(parts[2]) / 60.0
    m = _HMS_RE.fullmatch(text)
    if m and any(m.groups()):
        h = int(m.group(1) or 0)
        mins = int(m.group(2) or 0)
        secs = int(m.group(3) or 0)
        return h * 60 + mins + secs / 60.0
    return 0.0


class ScreenTimeStatus(BaseModel):
    device_id: str
    package_id: str
    used_minutes: float
    limit_minutes: int
    exceeded: bool
    enforced: bool = False
    message: str = ""


class ScreenTimeService:
    """Monitors daily Android app usage and suspends packages exceeding their threshold."""

    def __init__(
        self,
        device_repo: DeviceRepository,
        audit_repo: AuditRepository,
        factory: AdapterFactory,
    ) -> None:
        self._devices = device_repo
        self._audit = audit_repo
        self._factory = factory

    async def get_usage_minutes(self, device_id: str, package_id: str) -> float:
        dev = await self._devices.get(device_id)
        if dev.platform != Platform.ANDROID:
            raise UnsupportedCapabilityError("Screen-time guard is currently supported on Android devices.")
        adapter = self._factory.create(dev)
        if not isinstance(adapter, AndroidADBAdapter):
            raise UnsupportedCapabilityError("Expected AndroidADBAdapter.")

        await adapter.connect()
        try:
            res = await adapter._adb("shell", "dumpsys", "usagestats", package_id)
            for line in res.stdout.splitlines():
                if f"package={package_id}" in line and ("totalTimeUsed=" in line or "totalTimeVisible=" in line):
                    m = _TIME_RE.search(line)
                    if m:
                        val = m.group(1) or m.group(2)
                        return round(parse_android_duration_minutes(val), 2)
            return 0.0
        finally:
            await adapter.disconnect()

    async def enforce_limit(
        self,
        device_id: str,
        package_id: str = "com.instagram.android",
        limit_minutes: int = 30,
    ) -> ScreenTimeStatus:
        used = await self.get_usage_minutes(device_id, package_id)
        exceeded = used >= limit_minutes
        if not exceeded:
            return ScreenTimeStatus(
                device_id=device_id,
                package_id=package_id,
                used_minutes=used,
                limit_minutes=limit_minutes,
                exceeded=False,
                enforced=False,
                message=f"{package_id} usage ({used:.1f}m) is within {limit_minutes}m limit.",
            )

        dev = await self._devices.get(device_id)
        adapter = self._factory.create(dev)
        action = PlannedAction(
            action="suspend_package",
            target=device_id,
            operation_type=OperationType.CONFIGURATION,
            parameters={"package": package_id},
            risk_level=RiskLevel.MEDIUM,
            approval_required=False,
            reversible=True,
            rationale=f"Screen time {used:.1f}m >= {limit_minutes}m threshold.",
        )
        await adapter.connect()
        try:
            res = await adapter.execute_validated_action(action)
            ver = await adapter.verify_operation(action, res)
            await self._audit.record(
                AuditRecord(
                    task_id=res.task_id,
                    user_request=f"Enforce {limit_minutes}m screen time limit on {package_id}",
                    target_device=device_id,
                    planned_action=action.model_dump(mode="json"),
                    actual_action="suspend_package",
                    approval_status=ApprovalStatus.NOT_REQUIRED,
                    result=res.status,
                    exit_status=res.exit_code,
                    verification_evidence=ver.model_dump(mode="json"),
                    rollback_available=True,
                )
            )
            return ScreenTimeStatus(
                device_id=device_id,
                package_id=package_id,
                used_minutes=used,
                limit_minutes=limit_minutes,
                exceeded=True,
                enforced=(res.status == ActionStatus.SUCCEEDED and ver.verified),
                message=f"Suspended {package_id} ({used:.1f}m >= {limit_minutes}m).",
            )
        finally:
            await adapter.disconnect()

    async def unlock_package(self, device_id: str, package_id: str = "com.instagram.android") -> ActionStatus:
        dev = await self._devices.get(device_id)
        adapter = self._factory.create(dev)
        action = PlannedAction(
            action="unsuspend_package",
            target=device_id,
            operation_type=OperationType.CONFIGURATION,
            parameters={"package": package_id},
            risk_level=RiskLevel.LOW,
        )
        await adapter.connect()
        try:
            res = await adapter.execute_validated_action(action)
            await self._audit.record(
                AuditRecord(
                    task_id=res.task_id,
                    user_request=f"Unlock {package_id}",
                    target_device=device_id,
                    planned_action=action.model_dump(mode="json"),
                    actual_action="unsuspend_package",
                    approval_status=ApprovalStatus.APPROVED,
                    result=res.status,
                    exit_status=res.exit_code,
                )
            )
            return res.status
        finally:
            await adapter.disconnect()
