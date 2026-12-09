"""Autonomous background watchdog for periodic health and screen-time enforcement."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable
from pydantic import BaseModel, Field

from uada.adapters.factory import AdapterFactory
from uada.core.enums import Platform, Severity
from uada.db.repository import AuditRepository, DeviceRepository
from uada.db.session import Database
from uada.services.diagnostics import DiagnosticsService
from uada.services.screen_time import ScreenTimeService


class FocusRule(BaseModel):
    package_id: str = "com.instagram.android"
    limit_minutes: int = 30


class WatchdogReport(BaseModel):
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    devices_checked: int = 0
    offline_devices: list[str] = Field(default_factory=list)
    alerts: list[dict[str, Any]] = Field(default_factory=list)
    focus_actions: list[dict[str, Any]] = Field(default_factory=list)


class WatchdogService:
    """Runs periodic non-destructive health checks and pre-authorized focus limits."""

    def __init__(
        self,
        database: Database,
        factory: AdapterFactory,
        focus_rules: list[FocusRule] | None = None,
        on_report: Callable[[WatchdogReport], Any] | None = None,
    ) -> None:
        self._db = database
        self._factory = factory
        self.focus_rules = focus_rules or [FocusRule()]
        self._on_report = on_report
        self.last_report: WatchdogReport | None = None
        self.running = False
        self._task: asyncio.Task[None] | None = None

    async def run_once(self) -> WatchdogReport:
        report = WatchdogReport()
        async with self._db.session() as sess:
            drepo = DeviceRepository(sess)
            arepo = AuditRepository(sess)
            diag_svc = DiagnosticsService(drepo, self._factory)
            focus_svc = ScreenTimeService(drepo, arepo, self._factory)

            devices = await drepo.list_all(include_revoked=False)
            for dev in devices:
                if not dev.approved:
                    continue
                report.devices_checked += 1
                try:
                    findings = await diag_svc.run_diagnostics(dev.id, "general")
                    for f in findings:
                        if f.severity in {Severity.HIGH, Severity.CRITICAL}:
                            report.alerts.append(
                                {
                                    "device_id": dev.id,
                                    "category": f.category,
                                    "severity": f.severity.value,
                                    "finding": f.finding,
                                }
                            )
                    if dev.platform == Platform.ANDROID:
                        for rule in self.focus_rules:
                            st = await focus_svc.enforce_limit(
                                dev.id,
                                package_id=rule.package_id,
                                limit_minutes=rule.limit_minutes,
                            )
                            report.focus_actions.append(st.model_dump(mode="json"))
                except Exception:
                    report.offline_devices.append(dev.id)

        self.last_report = report
        if self._on_report is not None:
            res = self._on_report(report)
            if asyncio.iscoroutine(res):
                await res
        return report

    def start(self, interval_seconds: int = 300) -> None:
        if self.running:
            return
        self.running = True

        async def _loop() -> None:
            while self.running:
                try:
                    await self.run_once()
                except Exception:
                    pass
                await asyncio.sleep(interval_seconds)

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
