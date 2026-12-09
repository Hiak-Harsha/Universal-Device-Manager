"""Unit tests for Android ScreenTimeService (30m Instagram limit & suspend/unsuspend)."""

from __future__ import annotations

import pytest

from uada.adapters.android_adb import AndroidADBAdapter
from uada.adapters.factory import AdapterFactory
from uada.adapters.ssh_transport import CommandResult
from uada.core.enums import ActionStatus, ConnectionMethod, Platform
from uada.core.models import DeviceRecord
from uada.db.repository import AuditRepository, DeviceRepository
from uada.db.session import Database
from uada.services.screen_time import ScreenTimeService, parse_android_duration_minutes


class FakeUsageADBTransport:
    def __init__(self, used_str: str) -> None:
        self.used_str = used_str
        self.suspended = False

    async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult:
        if "get-state" in args:
            return CommandResult(0, "device\n", "")
        if "usagestats" in args:
            return CommandResult(0, f'  package=com.instagram.android totalTimeUsed="{self.used_str}"\n', "")
        if "suspend" in args and "unsuspend" not in args:
            self.suspended = True
            return CommandResult(0, "Package com.instagram.android new suspended state: true\n", "")
        if "unsuspend" in args:
            self.suspended = False
            return CommandResult(0, "Package com.instagram.android new suspended state: false\n", "")
        if "dumpsys" in args and "package" in args:
            return CommandResult(0, f"suspended={str(self.suspended).lower()}\n", "")
        return CommandResult(0, "", "")


def test_parse_android_duration_minutes() -> None:
    assert round(parse_android_duration_minutes("35m15s"), 2) == 35.25
    assert round(parse_android_duration_minutes("1h05m00s"), 2) == 65.0
    assert round(parse_android_duration_minutes("30:00"), 2) == 30.0


async def test_screen_time_enforce_and_unlock(tmp_path) -> None:
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'st.db'}")
    await db.init_models()
    try:
        dev = DeviceRecord(
            id="android_01",
            name="Phone",
            platform=Platform.ANDROID,
            connection_method=ConnectionMethod.ADB_WIRELESS,
            serial="192.168.31.192:35629",
            approved=True,
        )
        transport = FakeUsageADBTransport("42m10s")
        factory = AdapterFactory()
        factory.create = lambda d: AndroidADBAdapter(d, transport=transport)  # type: ignore[method-assign]

        async with db.session() as sess:
            drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
            await drepo.upsert(dev)
            svc = ScreenTimeService(drepo, arepo, factory, state_path=tmp_path / "focus_state.json")

            status = await svc.enforce_limit("android_01", "com.instagram.android", limit_minutes=30)
            assert status.exceeded is True
            assert status.enforced is True
            assert transport.suspended is True

            unlock_st = await svc.unlock_package("android_01", "com.instagram.android")
            assert unlock_st == ActionStatus.SUCCEEDED
            assert transport.suspended is False

            # After unlocking, re-checking at the same usage should NOT immediately re-lock
            status_after = await svc.enforce_limit("android_01", "com.instagram.android", limit_minutes=30)
            assert status_after.exceeded is False
            assert status_after.enforced is False
            assert transport.suspended is False

            # Only after using another 30+ minutes beyond unlock baseline does it re-lock
            transport.used_str = "1h15m00s"
            status_later = await svc.enforce_limit("android_01", "com.instagram.android", limit_minutes=30)
            assert status_later.exceeded is True
            assert status_later.enforced is True
            assert transport.suspended is True
    finally:
        await db.close()
