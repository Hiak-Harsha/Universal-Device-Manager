"""Phase 6 acceptance tests: DiagnosticsService and HealthReport."""

from __future__ import annotations

import pytest

from uada.adapters.factory import AdapterFactory
from uada.core.enums import ConnectionMethod, Platform
from uada.core.exceptions import DeviceRevokedError
from uada.core.models import DeviceRecord
from uada.db.repository import DeviceRepository
from uada.db.session import Database
from uada.services.diagnostics import DiagnosticsService


@pytest.fixture
async def db(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'diag.db'}")
    await database.init_models()
    yield database
    await database.close()


async def test_diagnostics_and_health_report(db: Database) -> None:
    factory = AdapterFactory()
    async with db.session() as sess:
        repo = DeviceRepository(sess)
        await repo.upsert(
            DeviceRecord(id="m1", name="Mock 1", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        svc = DiagnosticsService(repo, factory)
        report = await svc.generate_health_report("m1")
        assert report.device_id == "m1"
        assert report.hardware_count >= 1
        assert report.driver_count >= 1
        assert report.overall_health == "healthy"
        assert len(report.findings) >= 1

        await repo.upsert(
            DeviceRecord(id="m_rev", name="Revoked", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, revoked=True)
        )
        with pytest.raises(DeviceRevokedError):
            await svc.run_diagnostics("m_rev")
