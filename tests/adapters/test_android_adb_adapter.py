"""Phase 4 acceptance tests: AndroidADBAdapter (USB, unauthorized, APK install, diagnostics)."""

from __future__ import annotations

import pytest

from uada.adapters.android_adb import AndroidADBAdapter
from uada.adapters.ssh_transport import CommandResult
from uada.core.enums import ActionStatus, ConnectionMethod, DeviceStatus, Platform
from uada.core.exceptions import AuthenticationError, UnsupportedCapabilityError
from uada.core.models import DeviceRecord, PlannedAction


class FakeADBTransport:
    def __init__(self, *, unauthorized: bool = False) -> None:
        self.unauthorized = unauthorized
        self.packages: set[str] = {"com.example.app"}

    async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult:
        if "get-state" in args:
            if self.unauthorized:
                return CommandResult(1, "", "error: device unauthorized.")
            return CommandResult(0, "device\n", "")
        if "getprop" in args:
            key = args[-1]
            vals = {
                "ro.product.model": "Pixel 8",
                "ro.product.manufacturer": "Google",
                "ro.build.version.release": "15",
                "ro.product.cpu.abi": "arm64-v8a",
            }
            return CommandResult(0, vals.get(key, "") + "\n", "")
        if args[-4:] == ["pm", "list", "packages", "-3"]:
            return CommandResult(0, "\n".join(f"package:{p}" for p in sorted(self.packages)), "")
        if "install" in args:
            self.packages.add("com.uada.test")
            return CommandResult(0, "Success\n", "")
        if "uninstall" in args:
            pkg = args[-1]
            self.packages.discard(pkg)
            return CommandResult(0, "Success\n", "")
        if "pm" in args and "list" in args:
            pkg = args[-1]
            return CommandResult(0, f"package:{pkg}\n" if pkg in self.packages else "", "")
        if "dumpsys" in args:
            return CommandResult(0, "level: 85\nstatus: 2\n", "")
        if "df" in args:
            return CommandResult(0, "/data 128G 40G 88G 31% /data\n", "")
        return CommandResult(0, "", "")


def _android_device() -> DeviceRecord:
    return DeviceRecord(
        id="android_01",
        name="Pixel 8",
        platform=Platform.ANDROID,
        connection_method=ConnectionMethod.ADB_USB,
        serial="ABC123456",
    )


async def test_android_adb_connect_info_install_and_diagnostics(tmp_path) -> None:
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"PK\x03\x04mockapk")

    adapter = AndroidADBAdapter(_android_device(), transport=FakeADBTransport())
    assert await adapter.connect() == DeviceStatus.ONLINE

    info = await adapter.get_system_information()
    assert info.hostname == "Pixel 8"
    assert info.os_version == "15"

    caps = await adapter.discover_capabilities()
    assert caps.supports("install_software")
    assert not caps.supports("get_driver_inventory")

    pkgs = await adapter.list_installed_software()
    assert [p.package_id for p in pkgs] == ["com.example.app"]

    res = await adapter.install_software(str(apk))
    assert res.status == ActionStatus.SUCCEEDED

    uninst_action = PlannedAction(
        action="uninstall_software",
        target="android_01",
        parameters={"package": "com.example.app"},
    )
    ures = await adapter.execute_validated_action(uninst_action)
    assert ures.status == ActionStatus.SUCCEEDED
    ver = await adapter.verify_operation(uninst_action, ures)
    assert ver.verified is True

    findings = await adapter.run_diagnostics()
    assert len(findings) == 2

    with pytest.raises(UnsupportedCapabilityError):
        await adapter.get_driver_inventory()


async def test_android_adb_unauthorized_raises_auth_error() -> None:
    adapter = AndroidADBAdapter(_android_device(), transport=FakeADBTransport(unauthorized=True))
    with pytest.raises(AuthenticationError):
        await adapter.connect()


async def test_android_adb_falls_back_to_mdns_when_tailscale_unreachable() -> None:
    class FallbackADBTransport:
        async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult:
            if args[:1] == ["connect"]:
                return CommandResult(1, "failed to connect to 100.75.22.32:35629", "")
            if args == ["devices", "-l"]:
                return CommandResult(
                    0,
                    "List of devices attached\nadb-123._adb-tls-connect._tcp device model:A059\n",
                    "",
                )
            if "-s" in args and "adb-123._adb-tls-connect._tcp" in args and "get-state" in args:
                return CommandResult(0, "device\n", "")
            return CommandResult(1, "", "device '100.75.22.32:35629' not found")

    dev = DeviceRecord(
        id="android_01",
        name="Phone",
        platform=Platform.ANDROID,
        connection_method=ConnectionMethod.ADB_WIRELESS,
        host="100.75.22.32",
        port=35629,
        serial="100.75.22.32:35629",
    )
    adapter = AndroidADBAdapter(dev, transport=FallbackADBTransport())
    assert await adapter.connect() == DeviceStatus.ONLINE
    assert adapter._active_serial == "adb-123._adb-tls-connect._tcp"


async def test_android_adb_auto_discovers_mdns_services_endpoint() -> None:
    class MdnsADBTransport:
        async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult:
            if args == ["devices", "-l"]:
                return CommandResult(0, "List of devices attached\n", "")
            if args == ["mdns", "services"]:
                return CommandResult(0, "adb-xyz\t_adb-tls-connect._tcp\t192.168.31.192:35629\n", "")
            if args == ["connect", "192.168.31.192:35629"]:
                return CommandResult(0, "connected to 192.168.31.192:35629\n", "")
            if args == ["-s", "192.168.31.192:35629", "get-state"]:
                return CommandResult(0, "device\n", "")
            return CommandResult(1, "", "not found")

    dev = DeviceRecord(
        id="android_01",
        name="Phone",
        platform=Platform.ANDROID,
        connection_method=ConnectionMethod.ADB_WIRELESS,
        host="100.75.22.32",
        port=35629,
        serial="100.75.22.32:35629",
    )
    adapter = AndroidADBAdapter(dev, transport=MdnsADBTransport())
    assert await adapter.connect() == DeviceStatus.ONLINE
    assert adapter._active_serial == "192.168.31.192:35629"
