"""Phase 8 acceptance tests: YAML config manifest, diff, conflict detection, apply, and rollback."""

from __future__ import annotations

import pytest

from uada.adapters.factory import AdapterFactory
from uada.core.enums import ConnectionMethod, Platform
from uada.core.exceptions import PolicyViolationError, RollbackError
from uada.core.models import DeviceRecord
from uada.db.repository import AuditRepository, DeviceRepository, SnapshotRepository
from uada.db.session import Database
from uada.services.config_sync import ConfigSyncService


SAMPLE_YAML = """
configuration:
  name: developer_environment
  targets:
    - m1
  desired_state:
    packages:
      - git
      - python3
      - jq
    files:
      /etc/uada.conf: "mode=autonomous\\n"
  overrides:
    m1:
      packages:
        - ripgrep
"""


@pytest.fixture
async def db(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'cfg.db'}")
    await database.init_models()
    yield database
    await database.close()


async def test_config_diff_conflict_apply_and_rollback(db: Database) -> None:
    factory = AdapterFactory()
    async with db.session() as sess:
        drepo = DeviceRepository(sess)
        arepo = AuditRepository(sess)
        srepo = SnapshotRepository(sess)
        await drepo.upsert(
            DeviceRecord(id="m1", name="Mock 1", platform=Platform.MOCK, connection_method=ConnectionMethod.MOCK, approved=True)
        )
        svc = ConfigSyncService(drepo, arepo, srepo, factory)
        manifest = svc.load_manifest(SAMPLE_YAML)

        diff = await svc.diff(manifest, "m1")
        assert "jq" in diff.missing_packages
        assert "ripgrep" in diff.missing_packages
        assert diff.has_conflicts is True  # /etc/uada.conf already exists with mode=assisted

        with pytest.raises(PolicyViolationError):
            await svc.apply(manifest, "m1", approved=True, allow_overwrite_conflicts=False)

        snap_id, results = await svc.apply(manifest, "m1", approved=True, allow_overwrite_conflicts=True)
        assert len(results) >= 3

        adapter = factory.create(await drepo.get("m1"))
        assert await adapter.read_file("/etc/uada.conf") == "mode=autonomous\n"

        await svc.rollback(snap_id)
        assert await adapter.read_file("/etc/uada.conf") == "mode=assisted\n"
        installed_ids = {p.package_id for p in await adapter.list_installed_software()}
        assert "jq" not in installed_ids

        with pytest.raises(RollbackError):
            await svc.rollback("snap-nonexistent")
