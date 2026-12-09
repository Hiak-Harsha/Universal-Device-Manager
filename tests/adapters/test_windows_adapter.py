"""Phase 3 acceptance tests: WindowsAdapter (mocked PowerShell + local read-only smoke test)."""

from __future__ import annotations

import json
import sys

import pytest

from uada.adapters.ssh_transport import CommandResult
from uada.adapters.windows import WindowsAdapter
from uada.core.enums import ActionStatus, ConnectionMethod, DeviceStatus, Platform, Severity
from uada.core.exceptions import InsufficientPrivilegesError
from uada.core.models import DeviceRecord, PlannedAction


class FakePowerShellTransport:
    def __init__(self, *, is_admin: bool = False) -> None:
        self.is_admin = is_admin
        self.installed: set[str] = set()

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def run_ps(self, script: str, timeout: int = 30) -> CommandResult:
        if script.strip() == "Write-Output 'ok'":
            return CommandResult(0, "ok\n", "")
        if "Win32_OperatingSystem" in script:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "hostname": "WIN-LAPTOP",
                        "os_name": "Microsoft Windows 11",
                        "os_version": "10.0.26300",
                        "architecture": "64-bit",
                        "cpu_model": "Mock Ryzen",
                        "cpu_cores": 16,
                        "memory_total_mb": 16384,
                    }
                ),
                "",
            )
        if "WindowsPrincipal" in script:
            return CommandResult(
                0,
                json.dumps({"winget": True, "pnputil": True, "dism": True, "sfc": True, "is_admin": self.is_admin}),
                "",
            )
        if script.startswith("winget install --id "):
            pkg = script.split()[3]
            self.installed.add(pkg)
            return CommandResult(0, f"Successfully installed {pkg}", "")
        if script.startswith("winget list --id "):
            pkg = script.split()[3]
            return CommandResult(0 if pkg in self.installed else 1, pkg if pkg in self.installed else "", "")
        if "Win32_LogicalDisk" in script:
            return CommandResult(0, json.dumps([{"DeviceID": "C:", "SizeGB": 500, "FreeGB": 40}]), "")
        if "Get-PnpDevice | Where-Object" in script:
            return CommandResult(
                0,
                json.dumps([{"FriendlyName": "I2C HID Device", "Class": "HIDClass", "Status": "Error", "Problem": "CM_PROB_FAILED_START"}]),
                "",
            )
        if script == "pnputil /scan-devices":
            if not self.is_admin:
                return CommandResult(1, "", "Access is denied.")
            return CommandResult(0, "Scanning devices... done", "")
        return CommandResult(0, "", "")


def _win_device(method: ConnectionMethod = ConnectionMethod.LOCAL) -> DeviceRecord:
    return DeviceRecord(
        id="win_01",
        name="Windows Laptop",
        platform=Platform.WINDOWS,
        connection_method=method,
    )


async def test_windows_adapter_fake_install_verify_and_diagnostics() -> None:
    adapter = WindowsAdapter(_win_device(), transport=FakePowerShellTransport(is_admin=False))
    assert await adapter.connect() == DeviceStatus.ONLINE
    sys_info = await adapter.get_system_information()
    assert sys_info.hostname == "WIN-LAPTOP"

    caps = await adapter.discover_capabilities()
    assert caps.supports("install_software")
    assert caps.capabilities["repair_driver"].requires_admin is True

    action = PlannedAction(action="install_software", target="win_01", parameters={"package": "Python.Python.3.12"})
    res = await adapter.execute_validated_action(action)
    assert res.status == ActionStatus.SUCCEEDED

    ver = await adapter.verify_operation(action, res)
    assert ver.verified is True

    findings = await adapter.run_diagnostics("general")
    assert any(f.severity == Severity.HIGH and "I2C HID Device" in f.finding for f in findings)

    with pytest.raises(InsufficientPrivilegesError):
        await adapter.execute_validated_action(PlannedAction(action="repair_driver", target="win_01"))


@pytest.mark.skipif(sys.platform != "win32", reason="Local Windows smoke test")
async def test_windows_adapter_local_readonly_smoke() -> None:
    adapter = WindowsAdapter(_win_device(ConnectionMethod.LOCAL))
    assert await adapter.connect() == DeviceStatus.ONLINE
    info = await adapter.get_system_information()
    assert info.platform == Platform.WINDOWS
    assert info.hostname
    caps = await adapter.discover_capabilities()
    assert caps.supports("get_hardware_inventory")
    await adapter.disconnect()
