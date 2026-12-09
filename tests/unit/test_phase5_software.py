"""Phase 5 acceptance tests: SoftwareService resolution, allowlisting, install+verify, comparison."""

from __future__ import annotations

import pytest

from uada.adapters.factory import AdapterFactory
from uada.adapters.mock import MockBehavior
from uada.core.enums import ActionStatus, ConnectionMethod, Platform
from uada.core.exceptions import PolicyViolationError, VerificationError
from uada.core.models import DeviceRecord
from uada.db.repository import AuditRepository, DeviceRepository
from uada.db.session import Database
from uada.services.software import SoftwareService


@pytest.fixture
async def db(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'sw.db'}")
    await database.init_models()
    yield database
    await database.close()


async def test_software_resolve_install_verify_and_audit(db: Database) -> None:
    factory = AdapterFactory()
    async with db.session() as sess:
        drepo = DeviceRepository(sess)
        arepo = AuditRepository(sess)
        await drepo.upsert(
            DeviceRecord(id="m1", name="Mock 1", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        await drepo.upsert(
            DeviceRecord(id="m2", name="Mock 2", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )

        svc = SoftwareService(drepo, arepo, factory)
        plan = await svc.plan_install("m1", "vscode")
        assert plan.resolved_package == "vscode"
        assert plan.source == "mock_repo"

        res = await svc.apply_install(plan, approved=True, user_request="Install vscode on m1")
        assert res.status == ActionStatus.SUCCEEDED
        assert res.verification is not None and res.verification.verified is True

        audits = await arepo.list_recent()
        assert len(audits) == 1
        assert audits[0].target_device == "m1"

        cmp_res = await svc.compare_software("m1", "m2")
        assert "vscode" in cmp_res["only_on_m1"]

        outdated = await svc.find_outdated()
        assert "m1" in outdated and any(p.package_id == "git" for p in outdated["m1"])


async def test_software_rejects_untrusted_source_and_urls() -> None:
    with pytest.raises(PolicyViolationError):
        SoftwareService.resolve_package("python", Platform.WINDOWS, source="random_site")
    with pytest.raises(PolicyViolationError):
        SoftwareService.resolve_package("https://evil.example.com/setup.exe", Platform.WINDOWS)


async def test_software_verification_failure_raises_and_audits(db: Database) -> None:
    factory = AdapterFactory()
    factory.set_mock_behavior("m_fail", MockBehavior(verification_fails=True))
    async with db.session() as sess:
        drepo = DeviceRepository(sess)
        arepo = AuditRepository(sess)
        await drepo.upsert(
            DeviceRecord(id="m_fail", name="Mock Fail", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        svc = SoftwareService(drepo, arepo, factory)
        plan = await svc.plan_install("m_fail", "git")
        with pytest.raises(VerificationError):
            await svc.apply_install(plan, approved=True)
        audits = await arepo.list_recent()
        assert audits[0].result == ActionStatus.FAILED
