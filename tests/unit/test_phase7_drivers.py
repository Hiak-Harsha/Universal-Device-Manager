"""Phase 7 acceptance tests: driver diagnosis, ranked hypotheses, backup gate, approval, physical fault."""

from __future__ import annotations

import pytest

from uada.adapters.factory import AdapterFactory
from uada.core.enums import ActionStatus, ConnectionMethod, Platform
from uada.core.exceptions import ApprovalRequiredError, BackupError, PolicyViolationError
from uada.core.models import DeviceRecord, DriverInfo
from uada.db.repository import (
    AuditRepository,
    DeviceRepository,
    RepairHistoryRepository,
    SnapshotRepository,
)
from uada.db.session import Database
from uada.services.driver_repair import DriverRepairService


@pytest.fixture
async def db(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'drv.db'}")
    await database.init_models()
    yield database
    await database.close()


async def test_driver_diagnose_backup_approve_and_verify(db: Database) -> None:
    factory = AdapterFactory()
    async with db.session() as sess:
        drepo = DeviceRepository(sess)
        arepo = AuditRepository(sess)
        srepo = SnapshotRepository(sess)
        rrepo = RepairHistoryRepository(sess)

        await drepo.upsert(
            DeviceRecord(id="m1", name="Mock Laptop", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        svc = DriverRepairService(drepo, arepo, srepo, rrepo, factory)

        report = await svc.diagnose("m1", "Touchpad stopped responding", category="touchpad")
        assert len(report.hypotheses) >= 1
        assert len(report.repair_candidates) >= 1

        candidate = report.repair_candidates[0]
        with pytest.raises(ApprovalRequiredError):
            await svc.apply_repair(report.repair_id, candidate, approved=False)

        with pytest.raises(BackupError):
            await svc.apply_repair(report.repair_id, candidate, approved=True, simulate_backup_failure=True)

        res = await svc.apply_repair(report.repair_id, candidate, approved=True)
        assert res.status == ActionStatus.SUCCEEDED
        assert res.backup_ref is not None
        snap = await srepo.get(res.backup_ref)
        assert snap is not None and snap.snapshot_type == "driver_inventory"


async def test_driver_physical_fault_notice(db: Database) -> None:
    factory = AdapterFactory()
    async with db.session() as sess:
        drepo = DeviceRepository(sess)
        await drepo.upsert(
            DeviceRecord(id="m1", name="Mock Laptop", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        svc = DriverRepairService(
            drepo, AuditRepository(sess), SnapshotRepository(sess), RepairHistoryRepository(sess), factory
        )
        report = await svc.diagnose("m1", "Bluetooth adapter not detected at all", category="bluetooth")
        assert report.physical_fault_suspected is True
        assert report.physical_fault_notice is not None


def test_driver_replacement_policy_guards() -> None:
    working = DriverInfo(device_name="Touchpad", version="19.5.10.1", signed=True, status="OK")
    with pytest.raises(PolicyViolationError):
        DriverRepairService.validate_driver_replacement(working, "19.5.10.2", True, "random_forum")
    with pytest.raises(PolicyViolationError):
        DriverRepairService.validate_driver_replacement(working, "19.5.10.2", False, "oem")
    with pytest.raises(PolicyViolationError):
        DriverRepairService.validate_driver_replacement(working, "18.0.0.1", True, "oem")
