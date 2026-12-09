"""Adapter factory resolving Platform -> DeviceAdapter implementation."""

from __future__ import annotations

from uada.adapters.base import DeviceAdapter
from uada.adapters.mock import MockAdapter, MockBehavior
from uada.core.enums import Platform
from uada.core.exceptions import UnsupportedCapabilityError
from uada.core.models import DeviceRecord
from uada.core.secrets import SecretStore


class AdapterFactory:
    """Creates platform-specific DeviceAdapter instances."""

    def __init__(self, secret_store: SecretStore | None = None) -> None:
        self._secret_store = secret_store or SecretStore()
        self._mock_overrides: dict[str, MockBehavior] = {}
        self._mock_instances: dict[str, MockAdapter] = {}

    def set_mock_behavior(self, device_id: str, behavior: MockBehavior) -> None:
        self._mock_overrides[device_id] = behavior
        self._mock_instances.pop(device_id, None)

    def create(self, device: DeviceRecord) -> DeviceAdapter:
        if device.platform == Platform.MOCK:
            if device.id not in self._mock_instances:
                self._mock_instances[device.id] = MockAdapter(
                    device, behavior=self._mock_overrides.get(device.id)
                )
            else:
                self._mock_instances[device.id].device = device
            return self._mock_instances[device.id]
        if device.platform == Platform.LINUX:
            from uada.adapters.linux_ssh import LinuxSSHAdapter

            return LinuxSSHAdapter(device, secret_store=self._secret_store)
        if device.platform == Platform.WINDOWS:
            from uada.adapters.windows import WindowsAdapter

            return WindowsAdapter(device, secret_store=self._secret_store)
        if device.platform == Platform.MACOS:
            from uada.adapters.macos_ssh import MacOSSSHAdapter

            return MacOSSSHAdapter(device, secret_store=self._secret_store)
        if device.platform == Platform.ANDROID:
            from uada.adapters.android_adb import AndroidADBAdapter

            return AndroidADBAdapter(device)

        raise UnsupportedCapabilityError(f"No adapter available for platform '{device.platform}'.")
