"""macOS SSH device adapter (respecting SIP and TCC privacy restrictions)."""

from __future__ import annotations

import shlex
import uuid

from uada.adapters.base import DeviceAdapter
from uada.adapters.ssh_transport import AsyncSSHTransport, SSHTransport, validate_safe_token
from uada.core.enums import ActionStatus, ConfidenceLevel, DeviceStatus, Platform, Severity
from uada.core.exceptions import DeviceOfflineError, ExecutionError, UnsupportedCapabilityError
from uada.core.models import (
    ActionResult,
    CapabilityDeclaration,
    DeviceCapabilities,
    DeviceRecord,
    DiagnosticFinding,
    DriverInfo,
    HardwareDevice,
    PlannedAction,
    SoftwarePackage,
    SystemInfo,
    VerificationResult,
)
from uada.core.secrets import SecretStore


class MacOSSSHAdapter(DeviceAdapter):
    """Manages macOS hosts over SSH using Homebrew, system_profiler, and launchctl."""

    platform = Platform.MACOS

    def __init__(
        self,
        device: DeviceRecord,
        secret_store: SecretStore | None = None,
        transport: SSHTransport | None = None,
    ) -> None:
        super().__init__(device)
        self._secrets = secret_store or SecretStore()
        self._transport: SSHTransport = transport or AsyncSSHTransport()

    async def connect(self) -> DeviceStatus:
        if not self.device.host or not self.device.username:
            raise ExecutionError(f"macOS device '{self.device.id}' is missing host or username.")
        password = self._secrets.get_device_credential(self.device.id, "ssh_password")
        await self._transport.connect(
            host=self.device.host,
            port=self.device.port or 22,
            username=self.device.username,
            password=password,
        )
        self._connected = True
        return DeviceStatus.ONLINE

    async def disconnect(self) -> None:
        await self._transport.disconnect()
        self._connected = False

    async def get_status(self) -> DeviceStatus:
        if not self._connected:
            return DeviceStatus.DISCONNECTED
        try:
            res = await self._transport.run("echo ok", timeout=5)
            return DeviceStatus.ONLINE if res.exit_code == 0 else DeviceStatus.ERROR
        except DeviceOfflineError:
            self._connected = False
            return DeviceStatus.OFFLINE

    async def get_system_information(self) -> SystemInfo:
        res = await self._transport.run("hostname && sw_vers -productVersion && uname -m && sysctl -n hw.ncpu")
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        return SystemInfo(
            hostname=lines[0] if len(lines) > 0 else self.device.name,
            platform=Platform.MACOS,
            os_name="macOS",
            os_version=lines[1] if len(lines) > 1 else "unknown",
            architecture=lines[2] if len(lines) > 2 else "unknown",
            cpu_cores=int(lines[3]) if len(lines) > 3 and lines[3].isdigit() else None,
        )

    async def discover_capabilities(self) -> DeviceCapabilities:
        brew_res = await self._transport.run("command -v brew")
        has_brew = brew_res.exit_code == 0
        caps = {
            "get_system_information": CapabilityDeclaration(operation="get_system_information", supported=True),
            "list_installed_software": CapabilityDeclaration(operation="list_installed_software", supported=has_brew),
            "install_software": CapabilityDeclaration(operation="install_software", supported=has_brew),
            "uninstall_software": CapabilityDeclaration(operation="uninstall_software", supported=has_brew),
            "update_software": CapabilityDeclaration(operation="update_software", supported=has_brew),
            "get_hardware_inventory": CapabilityDeclaration(operation="get_hardware_inventory", supported=True),
            "get_driver_inventory": CapabilityDeclaration(
                operation="get_driver_inventory", supported=False, restrictions=["Protected by macOS SIP"]
            ),
            "get_logs": CapabilityDeclaration(operation="get_logs", supported=True),
            "run_diagnostics": CapabilityDeclaration(operation="run_diagnostics", supported=True),
            "verify_operation": CapabilityDeclaration(operation="verify_operation", supported=True),
        }
        missing = [] if has_brew else ["brew"]
        return DeviceCapabilities(platform=Platform.MACOS, capabilities=caps, missing_dependencies=missing)

    async def execute_validated_action(self, action: PlannedAction) -> ActionResult:
        if action.action == "install_software":
            return await self.install_software(action.parameters["package"], source=action.source)
        if action.action == "uninstall_software":
            return await self.uninstall_software(action.parameters["package"])
        if action.action == "update_software":
            return await self.update_software(action.parameters.get("package"))
        raise UnsupportedCapabilityError(f"Action '{action.action}' unsupported on macOS adapter.")

    async def read_file(self, path: str) -> str:
        return await self._transport.read_text(path)

    async def write_file(self, path: str, content: str) -> bool:
        await self._transport.write_text(path, content)
        return True

    async def list_installed_software(self) -> list[SoftwarePackage]:
        res = await self._transport.run("brew list --versions")
        if res.exit_code != 0:
            raise UnsupportedCapabilityError("Homebrew is not available on target macOS host.")
        pkgs = []
        for ln in res.stdout.splitlines():
            parts = ln.split()
            if len(parts) >= 2:
                pkgs.append(SoftwarePackage(name=parts[0], package_id=parts[0], version=parts[1], source="homebrew"))
        return pkgs

    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        pkg = validate_safe_token(package_id, "formula")
        res = await self._transport.run(f"brew install {shlex.quote(pkg)}", timeout=180)
        return ActionResult(
            task_id=f"task-{uuid.uuid4().hex[:8]}",
            action="install_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Installed {pkg} via Homebrew." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def uninstall_software(self, package_id: str) -> ActionResult:
        pkg = validate_safe_token(package_id, "formula")
        res = await self._transport.run(f"brew uninstall {shlex.quote(pkg)}", timeout=180)
        return ActionResult(
            task_id=f"task-{uuid.uuid4().hex[:8]}",
            action="uninstall_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Uninstalled {pkg}." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def update_software(self, package_id: str | None = None) -> ActionResult:
        cmd = f"brew upgrade {shlex.quote(validate_safe_token(package_id))}" if package_id else "brew upgrade"
        res = await self._transport.run(cmd, timeout=300)
        return ActionResult(
            task_id=f"task-{uuid.uuid4().hex[:8]}",
            action="update_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary="Homebrew upgrade completed." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        res = await self._transport.run("system_profiler SPHardwareDataType")
        return [HardwareDevice(name="Mac Hardware Profile", device_class="System", model=res.stdout.strip()[:200])]

    async def get_driver_inventory(self) -> list[DriverInfo]:
        return []

    async def get_logs(self, source: str = "system", limit: int = 50) -> list[str]:
        res = await self._transport.run(f"log show --last 5m --style compact | head -n {max(1, min(limit, 200))}")
        return res.stdout.splitlines()

    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        res = await self._transport.run("df -P / | tail -n 1")
        return [
            DiagnosticFinding(
                category="storage",
                finding="macOS root volume status",
                evidence=[res.stdout.strip()],
                severity=Severity.INFO,
                confidence=ConfidenceLevel.CONFIRMED,
            )
        ]

    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        return VerificationResult(
            verified=result.status == ActionStatus.SUCCEEDED,
            method="homebrew_exit_status",
            evidence={"exit_code": result.exit_code},
        )
