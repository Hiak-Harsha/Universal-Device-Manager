"""Unified Device Adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from uada.core.enums import DeviceStatus, Platform
from uada.core.exceptions import UnsupportedCapabilityError
from uada.core.models import (
    ActionResult,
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


class DeviceAdapter(ABC):
    """Abstract base class for all platform-specific device adapters."""

    platform: Platform

    def __init__(self, device: DeviceRecord) -> None:
        self.device = device
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    def ensure_supported(self, capabilities: DeviceCapabilities, operation: str) -> None:
        if not capabilities.supports(operation):
            raise UnsupportedCapabilityError(
                f"Operation '{operation}' is not supported on device '{self.device.id}' "
                f"({self.platform.value})."
            )

    @abstractmethod
    async def connect(self) -> DeviceStatus:
        """Establish an authenticated connection to the target device."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the active connection."""

    @abstractmethod
    async def get_status(self) -> DeviceStatus:
        """Check live connectivity and return current device status."""

    @abstractmethod
    async def get_system_information(self) -> SystemInfo:
        """Collect normalized OS, hardware, and runtime metadata."""

    @abstractmethod
    async def discover_capabilities(self) -> DeviceCapabilities:
        """Explicitly probe and declare supported/unsupported operations."""

    @abstractmethod
    async def execute_validated_action(self, action: PlannedAction) -> ActionResult:
        """Execute a pre-validated, allowlisted action."""

    @abstractmethod
    async def read_file(self, path: str) -> str:
        """Read a UTF-8 text file from the device."""

    @abstractmethod
    async def write_file(self, path: str, content: str) -> bool:
        """Write a UTF-8 text file to the device."""

    @abstractmethod
    async def list_installed_software(self) -> list[SoftwarePackage]:
        """Return installed software packages."""

    @abstractmethod
    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        """Install a software package from a trusted source."""

    @abstractmethod
    async def uninstall_software(self, package_id: str) -> ActionResult:
        """Uninstall a software package."""

    @abstractmethod
    async def update_software(self, package_id: str | None = None) -> ActionResult:
        """Update one or all outdated software packages."""

    @abstractmethod
    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        """Collect hardware devices and status."""

    @abstractmethod
    async def get_driver_inventory(self) -> list[DriverInfo]:
        """Collect driver versions, providers, and signature status."""

    @abstractmethod
    async def get_logs(self, source: str = "system", limit: int = 50) -> list[str]:
        """Fetch recent system or application logs."""

    @abstractmethod
    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        """Run non-destructive diagnostics for a given category."""

    @abstractmethod
    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        """Independently inspect post-operation device state to verify success."""

    async def get_raw_info(self, key: str) -> Any:
        """Optional helper for adapter-specific metadata."""
        return None
