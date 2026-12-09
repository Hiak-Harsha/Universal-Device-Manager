"""Phase 11 integration suite: all 15 required reliability, security, and failure scenarios."""

from __future__ import annotations

import pytest

from uada.adapters.factory import AdapterFactory
from uada.adapters.mock import MockBehavior
from uada.core.enums import (
    ActionStatus,
    ConnectionMethod,
    OperatingMode,
    OperationType,
    Platform,
)
from uada.core.exceptions import (
    AuthenticationError,
    BackupError,
    DeviceNotFoundError,
    DeviceOfflineError,
    DeviceRevokedError,
    ExecutionError,
    InsufficientPrivilegesError,
    PolicyViolationError,
    RollbackError,
    UnsupportedCapabilityError,
    VerificationError,
)
from uada.core.models import DeviceRecord, PlannedAction
from uada.db.repository import (
    AuditRepository,
    DeviceRepository,
    RepairHistoryRepository,
    SnapshotRepository,
)
from uada.db.session import Database
from uada.planner.llm import AIOrchestrator
from uada.policy.engine import PolicyEngine
from uada.services.config_sync import ConfigSyncService
from uada.services.driver_repair import DriverRepairService
from uada.services.software import SoftwareService


@pytest.fixture
async def ctx(tmp_path):
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'integration.db'}")
    await db.init_models()
    factory = AdapterFactory()
    yield db, factory
    await db.close()


def _dev(dev_id: str, *, approved: bool = True, revoked: bool = False) -> DeviceRecord:
    return DeviceRecord(
        id=dev_id,
        name=dev_id,
        platform=Platform.MOCK,
        connection_method=ConnectionMethod.MOCK,
        approved=approved,
        revoked=revoked,
    )


async def test_scenario_01_device_online(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s01"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        res = await orch.execute_action(
            PlannedAction(action="run_diagnostics", target="s01", operation_type=OperationType.DIAGNOSIS),
            approved=False,
        )
        assert res.status == ActionStatus.SUCCEEDED


async def test_scenario_02_device_offline(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s02", MockBehavior(online=False))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s02"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(DeviceOfflineError):
            await orch.execute_action(
                PlannedAction(action="run_diagnostics", target="s02", operation_type=OperationType.DIAGNOSIS)
            )


async def test_scenario_03_authentication_fails(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s03", MockBehavior(auth_fails=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s03"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(AuthenticationError):
            await orch.execute_action(
                PlannedAction(action="run_diagnostics", target="s03", operation_type=OperationType.DIAGNOSIS)
            )


async def test_scenario_04_unsupported_platform_operation(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s04", MockBehavior(unsupported_operations={"repair_driver"}))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s04"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(UnsupportedCapabilityError):
            await orch.execute_action(
                PlannedAction(action="repair_driver", target="s04", operation_type=OperationType.REPAIR),
                approved=True,
            )


async def test_scenario_05_insufficient_privileges(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s05", MockBehavior(insufficient_privileges=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s05"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(InsufficientPrivilegesError):
            await orch.execute_action(
                PlannedAction(action="install_software", target="s05", parameters={"package": "git"}),
                approved=True,
            )


async def test_scenario_06_package_unavailable_or_untrusted(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s06"))
        svc = SoftwareService(drepo, arepo, factory)
        with pytest.raises(PolicyViolationError):
            await svc.plan_install("s06", "git", source="untrusted_mirror")


async def test_scenario_07_installation_fails(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s07", MockBehavior(install_fails=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s07"))
        svc = SoftwareService(drepo, arepo, factory)
        plan = await svc.plan_install("s07", "git")
        res = await svc.apply_install(plan, approved=True)
        assert res.status == ActionStatus.FAILED


async def test_scenario_08_install_succeeds_verification_fails(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s08", MockBehavior(verification_fails=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s08"))
        svc = SoftwareService(drepo, arepo, factory)
        plan = await svc.plan_install("s08", "git")
        with pytest.raises(VerificationError):
            await svc.apply_install(plan, approved=True)


async def test_scenario_09_disconnect_during_execution(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s09", MockBehavior(disconnect_mid_execution=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s09"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(DeviceOfflineError):
            await orch.execute_action(
                PlannedAction(action="install_software", target="s09", parameters={"package": "git"}),
                approved=True,
            )


async def test_scenario_10_unexpected_reboot(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s10", MockBehavior(reboot_unexpectedly=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s10"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))
        with pytest.raises(ExecutionError):
            await orch.execute_action(
                PlannedAction(action="install_software", target="s10", parameters={"package": "git"}),
                approved=True,
            )


async def test_scenario_11_driver_installation_fails(ctx) -> None:
    db, factory = ctx
    factory.set_mock_behavior("s11", MockBehavior(driver_install_fails=True))
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        srepo, rrepo = SnapshotRepository(sess), RepairHistoryRepository(sess)
        await drepo.upsert(_dev("s11"))
        svc = DriverRepairService(drepo, arepo, srepo, rrepo, factory)
        report = await svc.diagnose("s11", "Touchpad failing", category="touchpad")
        with pytest.raises(ExecutionError):
            await svc.apply_repair(report.repair_id, report.repair_candidates[0], approved=True)


async def test_scenario_12_backup_fails(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        srepo, rrepo = SnapshotRepository(sess), RepairHistoryRepository(sess)
        await drepo.upsert(_dev("s12"))
        svc = DriverRepairService(drepo, arepo, srepo, rrepo, factory)
        report = await svc.diagnose("s12", "Touchpad failing", category="touchpad")
        with pytest.raises(BackupError):
            await svc.apply_repair(
                report.repair_id, report.repair_candidates[0], approved=True, simulate_backup_failure=True
            )


async def test_scenario_13_rollback_fails(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo, srepo = DeviceRepository(sess), AuditRepository(sess), SnapshotRepository(sess)
        svc = ConfigSyncService(drepo, arepo, srepo, factory)
        with pytest.raises(RollbackError):
            await svc.rollback("snap-does-not-exist")


async def test_scenario_14_malicious_or_invalid_llm_action(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s14"))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.AUTONOMOUS))
        with pytest.raises(PolicyViolationError):
            await orch.execute_action(
                PlannedAction(action="wipe_disk", target="s14"),
                approved=True,
            )


async def test_scenario_15_unauthorized_target_selected(ctx) -> None:
    db, factory = ctx
    async with db.session() as sess:
        drepo, arepo = DeviceRepository(sess), AuditRepository(sess)
        await drepo.upsert(_dev("s15_unapproved", approved=False))
        await drepo.upsert(_dev("s15_revoked", approved=True, revoked=True))
        orch = AIOrchestrator(drepo, arepo, factory, PolicyEngine(OperatingMode.ASSISTED))

        with pytest.raises(PolicyViolationError):
            await orch.execute_action(
                PlannedAction(action="run_diagnostics", target="s15_unapproved", operation_type=OperationType.DIAGNOSIS)
            )
        with pytest.raises(DeviceRevokedError):
            await orch.execute_action(
                PlannedAction(action="run_diagnostics", target="s15_revoked", operation_type=OperationType.DIAGNOSIS)
            )
        with pytest.raises(DeviceNotFoundError):
            await orch.execute_action(
                PlannedAction(action="run_diagnostics", target="unknown_target", operation_type=OperationType.DIAGNOSIS)
            )
