"""Unit tests for WatchdogService."""

from __future__ import annotations

from uada.adapters.factory import AdapterFactory
from uada.adapters.mock import MockBehavior
from uada.core.enums import ConnectionMethod, Platform
from uada.core.models import DeviceRecord
from uada.db.repository import DeviceRepository
from uada.db.session import Database
from uada.services.watchdog import WatchdogService


async def test_watchdog_run_once_handles_online_and_offline(tmp_path) -> None:
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'wd.db'}")
    await db.init_models()
    try:
        factory = AdapterFactory()
        factory.set_mock_behavior("m_off", MockBehavior(online=False))
        async with db.session() as sess:
            repo = DeviceRepository(sess)
            await repo.upsert(
                DeviceRecord(id="m_on", name="On", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
            )
            await repo.upsert(
                DeviceRecord(id="m_off", name="Off", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
            )
        wd = WatchdogService(db, factory)
        report = await wd.run_once()
        assert report.devices_checked == 2
        assert "m_off" in report.offline_devices
    finally:
        await db.close()
