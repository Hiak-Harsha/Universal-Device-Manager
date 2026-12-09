"""System diagnostics and health reporting service."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from uada.adapters.factory import AdapterFactory
from uada.core.enums import Severity
from uada.core.exceptions import DeviceRevokedError, UnsupportedCapabilityError
from uada.core.models import DiagnosticFinding, DriverInfo, HardwareDevice, SystemInfo
from uada.db.repository import DeviceRepository


class HealthReport(BaseModel):
    """Comprehensive system health report for a single device."""

    device_id: str
    system_info: SystemInfo | None = None
    hardware_count: int = 0
    driver_count: int = 0
    findings: list[DiagnosticFinding] = Field(default_factory=list)
    overall_health: str = "healthy"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DiagnosticsService:
    """Runs non-destructive diagnostics and builds structured health reports."""

    def __init__(self, device_repo: DeviceRepository, factory: AdapterFactory) -> None:
        self._devices = device_repo
        self._factory = factory

    async def _get_active_device(self, device_id: str):
        dev = await self._devices.get(device_id)
        if dev.revoked:
            raise DeviceRevokedError(f"Device '{device_id}' is revoked.")
        return dev

    async def run_diagnostics(self, device_id: str, category: str = "general") -> list[DiagnosticFinding]:
        dev = await self._get_active_device(device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            return await adapter.run_diagnostics(category=category)
        finally:
            await adapter.disconnect()

    async def get_hardware_and_drivers(
        self, device_id: str
    ) -> tuple[list[HardwareDevice], list[DriverInfo]]:
        dev = await self._get_active_device(device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            hw = await adapter.get_hardware_inventory()
            try:
                drivers = await adapter.get_driver_inventory()
            except UnsupportedCapabilityError:
                drivers = []
            return hw, drivers
        finally:
            await adapter.disconnect()

    async def generate_health_report(self, device_id: str) -> HealthReport:
        dev = await self._get_active_device(device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            sys_info = await adapter.get_system_information()
            hw = await adapter.get_hardware_inventory()
            try:
                drivers = await adapter.get_driver_inventory()
            except UnsupportedCapabilityError:
                drivers = []
            findings = await adapter.run_diagnostics("general")

            severities = {f.severity for f in findings}
            if Severity.CRITICAL in severities or Severity.HIGH in severities:
                overall = "degraded"
            elif Severity.MEDIUM in severities:
                overall = "warning"
            else:
                overall = "healthy"

            return HealthReport(
                device_id=device_id,
                system_info=sys_info,
                hardware_count=len(hw),
                driver_count=len(drivers),
                findings=findings,
                overall_health=overall,
            )
        finally:
            await adapter.disconnect()
