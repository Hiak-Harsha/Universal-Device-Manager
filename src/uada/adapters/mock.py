"""Deterministic MockAdapter for testing all control-plane and failure scenarios."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from uada.adapters.base import DeviceAdapter
from uada.core.enums import (
    ActionStatus,
    ConfidenceLevel,
    DeviceStatus,
    Platform,
    Severity,
)
from uada.core.exceptions import (
    AuthenticationError,
    DeviceOfflineError,
    ExecutionError,
    InsufficientPrivilegesError,
    UnsupportedCapabilityError,
)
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


@dataclass
class MockBehavior:
    """Configurable failure and state simulation flags for tests."""

    online: bool = True
    auth_fails: bool = False
    insufficient_privileges: bool = False
    disconnect_mid_execution: bool = False
    reboot_unexpectedly: bool = False
    install_fails: bool = False
    verification_fails: bool = False
    driver_install_fails: bool = False
    unsupported_operations: set[str] = field(default_factory=set)


class MockAdapter(DeviceAdapter):
    """In-memory mock device adapter for unit, integration, and failure testing."""

    platform = Platform.MOCK

    def __init__(self, device: DeviceRecord, behavior: MockBehavior | None = None) -> None:
        super().__init__(device)
        self.behavior = behavior or MockBehavior()
        self.files: dict[str, str] = {"/etc/uada.conf": "mode=assisted\n"}
        self.packages: dict[str, SoftwarePackage] = {
            "git": SoftwarePackage(
                name="Git",
                package_id="git",
                version="2.43.0",
                available_version="2.44.0",
                source="mock_repo",
                outdated=True,
            ),
            "python3": SoftwarePackage(
                name="Python 3",
                package_id="python3",
                version="3.12.2",
                source="mock_repo",
                outdated=False,
            ),
        }
        self.hardware: list[HardwareDevice] = [
            HardwareDevice(
                name="Mock Precision Touchpad",
                device_class="HIDClass",
                manufacturer="Synaptics",
                hardware_id="HID\\VID_06CB&PID_7E7E",
                status="OK",
                driver_provider="Synaptics",
                driver_version="19.5.10.1",
            )
        ]
        self.drivers: list[DriverInfo] = [
            DriverInfo(
                device_name="Mock Precision Touchpad",
                hardware_id="HID\\VID_06CB&PID_7E7E",
                inf_name="oem12.inf",
                provider="Synaptics",
                version="19.5.10.1",
                signed=True,
                status="OK",
            )
        ]

    def _check_ready(self, operation: str) -> None:
        if operation in self.behavior.unsupported_operations:
            raise UnsupportedCapabilityError(f"Operation '{operation}' unsupported on mock device.")
        if not self.behavior.online:
            raise DeviceOfflineError(f"Device '{self.device.id}' is offline.")
        if self.behavior.auth_fails:
            raise AuthenticationError(f"Authentication failed for '{self.device.id}'.")
        if self.behavior.insufficient_privileges:
            raise InsufficientPrivilegesError(f"Insufficient privileges for '{operation}'.")

    async def connect(self) -> DeviceStatus:
        if not self.behavior.online:
            self._connected = False
            raise DeviceOfflineError(f"Device '{self.device.id}' is unreachable.")
        if self.behavior.auth_fails:
            self._connected = False
            raise AuthenticationError(f"Authentication failed for '{self.device.id}'.")
        self._connected = True
        return DeviceStatus.ONLINE

    async def disconnect(self) -> None:
        self._connected = False

    async def get_status(self) -> DeviceStatus:
        if not self.behavior.online:
            self._connected = False
            return DeviceStatus.OFFLINE
        return DeviceStatus.ONLINE if self._connected else DeviceStatus.DISCONNECTED

    async def get_system_information(self) -> SystemInfo:
        self._check_ready("get_system_information")
        return SystemInfo(
            hostname=self.device.name,
            platform=self.device.platform,
            os_name="MockOS",
            os_version="1.0",
            architecture="x86_64",
            kernel_version="6.8.0-mock",
            cpu_model="MockCPU",
            cpu_cores=8,
            memory_total_mb=16384,
            uptime_seconds=3600,
        )

    async def discover_capabilities(self) -> DeviceCapabilities:
        ops = [
            "get_system_information",
            "read_file",
            "write_file",
            "list_installed_software",
            "install_software",
            "uninstall_software",
            "update_software",
            "get_hardware_inventory",
            "get_driver_inventory",
            "get_logs",
            "run_diagnostics",
            "verify_operation",
            "repair_driver",
        ]
        caps = {
            op: CapabilityDeclaration(
                operation=op,
                supported=op not in self.behavior.unsupported_operations,
                requires_admin=op in {"install_software", "uninstall_software", "update_software", "write_file", "repair_driver"},
                verification_method="mock_state_check",
            )
            for op in ops
        }
        return DeviceCapabilities(platform=self.device.platform, capabilities=caps)

    async def execute_validated_action(self, action: PlannedAction) -> ActionResult:
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        self._check_ready(action.action)

        if self.behavior.disconnect_mid_execution:
            self._connected = False
            self.behavior.online = False
            raise DeviceOfflineError(f"Device '{self.device.id}' disconnected during execution.")

        if self.behavior.reboot_unexpectedly:
            self._connected = False
            raise ExecutionError(f"Device '{self.device.id}' rebooted unexpectedly during '{action.action}'.")

        if action.action == "install_software":
            pkg = action.parameters["package"]
            res = await self.install_software(pkg, source=action.source)
            res.task_id = task_id
            return res
        if action.action == "uninstall_software":
            pkg = action.parameters["package"]
            res = await self.uninstall_software(pkg)
            res.task_id = task_id
            return res
        if action.action == "update_software":
            pkg = action.parameters.get("package")
            res = await self.update_software(pkg)
            res.task_id = task_id
            return res
        if action.action == "write_file":
            ok = await self.write_file(action.parameters["path"], action.parameters["content"])
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
                summary=f"Wrote {action.parameters['path']}",
                rollback_available=True,
            )
        if action.action == "repair_driver":
            if self.behavior.driver_install_fails:
                raise ExecutionError("Driver installation failed (simulated PnP error 0xE000024B).")
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary="Driver repaired on mock device.",
                rollback_available=True,
            )
        if action.action == "run_diagnostics":
            findings = await self.run_diagnostics(action.parameters.get("category", "general"))
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary=f"Collected {len(findings)} diagnostic finding(s).",
                output={"findings": [f.model_dump() for f in findings]},
            )

        raise UnsupportedCapabilityError(f"Unsupported action '{action.action}' in MockAdapter.")

    async def read_file(self, path: str) -> str:
        self._check_ready("read_file")
        if path not in self.files:
            raise ExecutionError(f"File not found: {path}")
        return self.files[path]

    async def write_file(self, path: str, content: str) -> bool:
        self._check_ready("write_file")
        self.files[path] = content
        return True

    async def list_installed_software(self) -> list[SoftwarePackage]:
        self._check_ready("list_installed_software")
        return list(self.packages.values())

    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        self._check_ready("install_software")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if self.behavior.install_fails:
            return ActionResult(
                task_id=task_id,
                action="install_software",
                target=self.device.id,
                status=ActionStatus.FAILED,
                exit_code=1,
                error=f"Simulated installation failure for '{package_id}'.",
            )
        self.packages[package_id] = SoftwarePackage(
            name=package_id,
            package_id=package_id,
            version="1.0.0",
            source=source or "mock_repo",
            outdated=False,
        )
        return ActionResult(
            task_id=task_id,
            action="install_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED,
            summary=f"Installed {package_id} 1.0.0",
            rollback_available=True,
        )

    async def uninstall_software(self, package_id: str) -> ActionResult:
        self._check_ready("uninstall_software")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        self.packages.pop(package_id, None)
        return ActionResult(
            task_id=task_id,
            action="uninstall_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED,
            summary=f"Uninstalled {package_id}",
        )

    async def update_software(self, package_id: str | None = None) -> ActionResult:
        self._check_ready("update_software")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        updated = []
        for k, pkg in list(self.packages.items()):
            if (package_id is None or k == package_id) and pkg.outdated and pkg.available_version:
                pkg.version = pkg.available_version
                pkg.available_version = None
                pkg.outdated = False
                updated.append(k)
        return ActionResult(
            task_id=task_id,
            action="update_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED,
            summary=f"Updated packages: {updated or ['none']}",
            output={"updated": updated},
        )

    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        self._check_ready("get_hardware_inventory")
        return list(self.hardware)

    async def get_driver_inventory(self) -> list[DriverInfo]:
        self._check_ready("get_driver_inventory")
        return list(self.drivers)

    async def get_logs(self, source: str = "system", limit: int = 50) -> list[str]:
        self._check_ready("get_logs")
        return [f"[{source}] Mock log entry #{i}" for i in range(1, min(limit, 5) + 1)]

    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        self._check_ready("run_diagnostics")
        return [
            DiagnosticFinding(
                category=category,
                finding="Mock system health check passed.",
                evidence=["CPU load nominal", "Disk health OK"],
                severity=Severity.INFO,
                probable_cause="No fault detected",
                confidence=ConfidenceLevel.CONFIRMED,
                recommended_action="None",
            )
        ]

    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        if self.behavior.verification_fails:
            return VerificationResult(
                verified=False,
                method="mock_state_check",
                evidence={"expected": action.action, "observed": "missing"},
                notes="Simulated post-execution verification failure.",
            )
        if action.action == "install_software":
            pkg = action.parameters.get("package", "")
            installed = pkg in self.packages
            return VerificationResult(
                verified=installed,
                method="package_registry_check",
                evidence={"package": pkg, "installed": installed},
                notes="Verified package present." if installed else "Package missing after install.",
            )
        return VerificationResult(
            verified=result.status == ActionStatus.SUCCEEDED,
            method="mock_state_check",
            evidence={"status": result.status.value},
            notes="Verified mock operation state.",
        )
