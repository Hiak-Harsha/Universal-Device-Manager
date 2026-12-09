"""Phase 2 acceptance tests: SSH transport, LinuxSSHAdapter, capability discovery, injection guard."""

from __future__ import annotations

import pytest

from uada.adapters.linux_ssh import LinuxSSHAdapter
from uada.adapters.ssh_transport import CommandResult
from uada.core.enums import ActionStatus, ConnectionMethod, DeviceStatus, Platform
from uada.core.exceptions import AuthenticationError, DeviceOfflineError, ExecutionError
from uada.core.models import DeviceRecord, PlannedAction
from uada.core.secrets import InMemorySecretBackend, SecretStore


class FakeSSHTransport:
    def __init__(self, *, offline: bool = False, auth_fail: bool = False) -> None:
        self.offline = offline
        self.auth_fail = auth_fail
        self.connected = False
        self.commands: list[str] = []
        self.installed: set[str] = {"curl"}
        self.files: dict[str, str] = {"/etc/hosts": "127.0.0.1 localhost\n"}

    async def connect(self, host, port, username, password=None, client_keys=None, timeout=15) -> None:
        if self.offline:
            raise DeviceOfflineError("unreachable")
        if self.auth_fail:
            raise AuthenticationError("bad key")
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def run(self, command: str, timeout: int = 30) -> CommandResult:
        if self.offline:
            raise DeviceOfflineError("lost connection")
        self.commands.append(command)
        if command == "echo ok":
            return CommandResult(0, "ok\n", "")
        if "uname -m" in command:
            return CommandResult(0, 'linux-box\nx86_64\n6.8.0\n4\nNAME="Ubuntu"\nVERSION_ID="24.04"\n', "")
        if command == "command -v apt-get":
            return CommandResult(0, "/usr/bin/apt-get\n", "")
        if command.startswith("command -v "):
            tool = command.split()[-1]
            if tool in {"systemctl", "journalctl", "lsblk", "lspci"}:
                return CommandResult(0, f"/usr/bin/{tool}\n", "")
            return CommandResult(1, "", "")
        if "apt-get install -y" in command:
            pkg = command.split()[-1].strip("'")
            self.installed.add(pkg)
            return CommandResult(0, f"Installed {pkg}", "")
        if command.startswith("dpkg -s "):
            pkg = command.split()[-1].strip("'")
            return CommandResult(0 if pkg in self.installed else 1, "", "")
        if command.startswith("df -P /"):
            return CommandResult(0, "/dev/sda1 100G 42G 58G 42% /", "")
        if "systemctl --failed" in command:
            return CommandResult(0, "", "")
        return CommandResult(0, "", "")

    async def read_text(self, path: str) -> str:
        return self.files[path]

    async def write_text(self, path: str, content: str) -> None:
        self.files[path] = content


def _linux_device() -> DeviceRecord:
    return DeviceRecord(
        id="linux_01",
        name="Ubuntu Lab",
        platform=Platform.LINUX,
        connection_method=ConnectionMethod.SSH,
        host="100.64.0.10",
        username="admin",
    )


async def test_linux_ssh_connect_discover_install_and_verify() -> None:
    transport = FakeSSHTransport()
    secrets = SecretStore(backend=InMemorySecretBackend())
    adapter = LinuxSSHAdapter(_linux_device(), secret_store=secrets, transport=transport)

    assert await adapter.connect() == DeviceStatus.ONLINE
    sys_info = await adapter.get_system_information()
    assert sys_info.os_name == "Ubuntu"
    assert sys_info.cpu_cores == 4

    caps = await adapter.discover_capabilities()
    assert caps.supports("install_software")
    assert "smartctl" in caps.missing_dependencies

    action = PlannedAction(
        action="install_software",
        target="linux_01",
        parameters={"package": "git"},
        requires_admin=True,
    )
    res = await adapter.execute_validated_action(action)
    assert res.status == ActionStatus.SUCCEEDED

    ver = await adapter.verify_operation(action, res)
    assert ver.verified is True

    findings = await adapter.run_diagnostics("storage")
    assert any("42%" in f.finding for f in findings)


async def test_linux_ssh_rejects_shell_injection_tokens() -> None:
    adapter = LinuxSSHAdapter(_linux_device(), transport=FakeSSHTransport())
    await adapter.connect()
    with pytest.raises(ExecutionError):
        await adapter.install_software("git; rm -rf /")


async def test_linux_ssh_offline_and_auth_failures() -> None:
    offline_adapter = LinuxSSHAdapter(_linux_device(), transport=FakeSSHTransport(offline=True))
    with pytest.raises(DeviceOfflineError):
        await offline_adapter.connect()

    auth_adapter = LinuxSSHAdapter(_linux_device(), transport=FakeSSHTransport(auth_fail=True))
    with pytest.raises(AuthenticationError):
        await auth_adapter.connect()
