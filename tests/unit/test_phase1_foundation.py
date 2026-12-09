"""Phase 1 acceptance tests: foundation, DB, SecretStore, Enrollment, MockAdapter, CLI."""

from __future__ import annotations

import json
import pytest
from typer.testing import CliRunner

from uada.adapters.factory import AdapterFactory
from uada.adapters.mock import MockAdapter, MockBehavior
from uada.cli.app import app as cli_app
from uada.core.enums import ConnectionMethod, DeviceStatus, Platform
from uada.core.exceptions import DeviceNotFoundError, DeviceRevokedError
from uada.core.models import DeviceRecord, EnrollmentRequest
from uada.core.secrets import InMemorySecretBackend, SecretStore
from uada.db.repository import DeviceRepository
from uada.db.session import Database
from uada.services.enrollment import EnrollmentService


@pytest.fixture
async def db(tmp_path):
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await database.init_models()
    yield database
    await database.close()


async def test_device_repository_crud(db: Database) -> None:
    async with db.session() as sess:
        repo = DeviceRepository(sess)
        dev = DeviceRecord(
            id="dev_01",
            name="Test Laptop",
            platform=Platform.MOCK,
            connection_method=ConnectionMethod.MOCK,
        )
        saved = await repo.upsert(dev)
        assert saved.id == "dev_01"

        fetched = await repo.get("dev_01")
        assert fetched.name == "Test Laptop"

        all_devs = await repo.list_all()
        assert len(all_devs) == 1

        await repo.delete("dev_01")
        with pytest.raises(DeviceNotFoundError):
            await repo.get("dev_01")


async def test_enrollment_connect_and_revoke(db: Database) -> None:
    secrets = SecretStore(backend=InMemorySecretBackend())
    factory = AdapterFactory(secret_store=secrets)

    async with db.session() as sess:
        repo = DeviceRepository(sess)
        svc = EnrollmentService(repo, factory, secret_store=secrets)

        req = EnrollmentRequest(
            id="mock_01",
            name="Mock Workstation",
            platform=Platform.MOCK,
            connection_method=ConnectionMethod.MOCK,
        )
        enrolled = await svc.enroll(
            req,
            approve=True,
            test_connection=True,
            credential_secret="super-secret-token",
        )
        assert enrolled.status == DeviceStatus.ONLINE
        assert enrolled.approved is True
        assert enrolled.system_info is not None
        assert enrolled.capabilities is not None
        assert enrolled.capabilities.supports("install_software")
        assert secrets.get_device_credential("mock_01", "ssh_password") == "super-secret-token"

        revoked = await svc.revoke_device("mock_01")
        assert revoked.revoked is True
        assert revoked.approved is False
        assert revoked.status == DeviceStatus.REVOKED
        assert secrets.get_device_credential("mock_01", "ssh_password") is None

        with pytest.raises(DeviceRevokedError):
            await svc.connect_device("mock_01")


def test_secret_store_never_leaks_in_repr() -> None:
    secrets = SecretStore(backend=InMemorySecretBackend())
    secrets.set_secret("k1", "my-top-secret")
    assert "my-top-secret" not in repr(secrets)


def test_cli_status_and_security_json(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UADA_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    res = runner.invoke(cli_app, ["status", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["operating_mode"] == "assisted"
    assert "prerequisites" in payload

    sec = runner.invoke(cli_app, ["security", "status", "--json"])
    assert sec.exit_code == 0, sec.output
    sec_payload = json.loads(sec.output)
    assert sec_payload["arbitrary_llm_shell_blocked"] is True
